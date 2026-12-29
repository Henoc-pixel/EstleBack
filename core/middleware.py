"""Middleware Anti-Bot, WAF applicatif & Durcissement Sécurité ETSLE.

- Bloque instantanément (HTTP 404, 0 requête SQL) les sondes automatisées de robots
  ciblant les chemins d'administration standards (/admin, /wp-admin, /api/v1/admin, etc.).
- Plafond JSON strict à 2 Mo (HTTP 413) pour prévenir les attaques DoS par payload massif.
- Rate limiting global par IP sur /api/* (240 req / 60s, HTTP 429) avec purge automatique.
- Protection Anti-HPP (HTTP Parameter Pollution) sur les paramètres scalaires de /api/*.
- En-têtes HTTP de sécurité modernes (nosniff, DENY, CSP api, Cache-Control: no-store sur auth/admin).
"""

import ipaddress
import logging
import os
import threading
import time
from collections import deque

from django.conf import settings
from django.http import HttpResponseNotFound, JsonResponse

security_logger = logging.getLogger("etsle.security")

_redis_client = None
_redis_init_done = False


def _get_redis_client():
    global _redis_client, _redis_init_done
    if _redis_init_done:
        return _redis_client
    _redis_init_done = True
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    if not redis_url:
        return None
    try:
        import redis

        _redis_client = redis.Redis.from_url(
            redis_url, socket_connect_timeout=1.5, socket_timeout=1.5, decode_responses=True
        )
        _redis_client.ping()
    except Exception:
        _redis_client = None
    return _redis_client

BLOCKED_BOT_PREFIXES = (
    "/admin",
    "/wp-admin",
    "/wp-login",
    "/phpmyadmin",
    "/administrator",
    "/backoffice",
    "/.env",
    "/.git",
    "/api/v1/admin",
    "/api/v1/auth/admin",
)

_CUSTOM_ADMIN_PATH = "/" + os.getenv("DJANGO_ADMIN_PATH", "vault-estle-x9k").strip("/")
PRIVATE_STUDIO_PREFIXES = (
    _CUSTOM_ADMIN_PATH,
    "/vault-estle-x9k",
    "/api/v1/v-ctrl-x9k",
    "/api/v1/auth/v-ctrl-x9k",
)

SENSITIVE_NOSTORE_PREFIXES = (
    "/api/v1/auth/",
    "/api/v1/v-ctrl-x9k/",
    "/api/v1/orders/",
)

JSON_MAX_BYTES = 2 * 1024 * 1024  # 2 Mo max sur les payloads JSON
GLOBAL_RATE_LIMIT_MAX = 240
GLOBAL_RATE_LIMIT_WINDOW_SEC = 60.0

# Règles strictes anti-brute-force (max_requêtes, fenêtre_secondes) par endpoint sensible
SENSITIVE_RATE_LIMITS: dict[str, tuple[int, float]] = {
    "/api/v1/auth/login": (10, 300.0),
    "/api/v1/auth/2fa/verify": (8, 300.0),
    "/api/v1/auth/reset-password": (8, 300.0),
    "/api/v1/auth/send-verification-code": (8, 300.0),
    "/api/v1/auth/register": (10, 300.0),
    "/api/v1/auth/forgot-password": (10, 300.0),
    "/api/v1/auth/google": (15, 300.0),
    "/api/v1/orders/track": (15, 300.0),
    "/api/v1/promos/validate": (15, 300.0),
}

_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = {}
_last_cleanup = 0.0


def _is_trusted_proxy(remote: str) -> bool:
    trusted_proxies = getattr(settings, "TRUSTED_PROXY_IPS", {"127.0.0.1", "::1"})
    if remote in trusted_proxies:
        return True
    if getattr(settings, "TRUST_DOCKER_PROXY", True):
        try:
            ip_obj = ipaddress.ip_address(remote)
            if ip_obj.is_private or ip_obj.is_loopback:
                return True
        except ValueError:
            return False
    return False


def _get_client_ip(request) -> str:
    remote = (request.META.get("REMOTE_ADDR") or "unknown").strip()
    if _is_trusted_proxy(remote):
        cf_ip = (request.META.get("HTTP_CF_CONNECTING_IP") or "").strip()
        if cf_ip:
            return cf_ip[:64]
        xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
        if xff:
            return xff.split(",")[0].strip()[:64]
    return remote[:64]


def _check_rate_bucket(bucket_key: str, max_requests: int, window_sec: float) -> bool:
    # 1. Mode distribué Redis (partagé entre tous les workers Uvicorn/Gunicorn en production)
    rcli = _get_redis_client()
    if rcli is not None:
        try:
            rkey = f"etsle:rl:{bucket_key}"
            pipe = rcli.pipeline()
            pipe.incr(rkey)
            pipe.expire(rkey, int(window_sec), nx=True)
            count, _ = pipe.execute()
            return int(count) <= max_requests
        except Exception:
            pass

    # 2. Fallback fenêtre glissante en mémoire (dev local / sans Redis)
    global _last_cleanup
    now = time.monotonic()
    cutoff = now - window_sec
    with _rate_lock:
        if now - _last_cleanup > 120.0:
            stale = [k for k, dq in _rate_buckets.items() if not dq or dq[-1] < (now - 300.0)]
            for k in stale:
                del _rate_buckets[k]
            _last_cleanup = now

        dq = _rate_buckets.get(bucket_key)
        if dq is None:
            dq = deque()
            _rate_buckets[bucket_key] = dq
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= max_requests:
            return False
        dq.append(now)
        return True


def _track_error_spike(status_code: int, path: str, ip: str) -> None:
    """Détecte les pics d'erreurs 401/403/429/500 et remonte une alerte vers les logs / Sentry."""
    if status_code not in (401, 403, 429, 500):
        return
    if not _check_rate_bucket(f"errspike:{status_code}", 25, 60.0):
        msg = f"[SECURITY_SPIKE] Pic d'erreurs HTTP {status_code} détecté sur {path} (dernier IP: {ip})"
        security_logger.warning(msg)
        if getattr(settings, "SENTRY_DSN", ""):
            try:
                import sentry_sdk

                sentry_sdk.capture_message(msg, level="warning")
            except Exception:
                pass


class EstleSecurityShieldMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path.lower()

        # 1. Blocage immédiat des sondes bots (/admin, /wp-admin, /.env, etc.)
        for prefix in BLOCKED_BOT_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                resp = HttpResponseNotFound("Not Found")
                resp["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                return resp

        is_api = path.startswith("/api/")

        if is_api:
            # 2. Plafond strict 2 Mo sur les requêtes JSON (anti-DoS)
            ctype = (request.META.get("CONTENT_TYPE") or "").lower()
            if "application/json" in ctype:
                try:
                    content_length = int(request.META.get("CONTENT_LENGTH") or 0)
                except (ValueError, TypeError):
                    content_length = 0
                if content_length > JSON_MAX_BYTES:
                    return JsonResponse(
                        {"detail": "Payload JSON trop volumineux (limite : 2 Mo)."},
                        status=413,
                    )

            # 3. Anti-HPP (HTTP Parameter Pollution) : rejeter les paramètres scalaires dupliqués
            if request.GET:
                for key in request.GET.keys():
                    if len(request.GET.getlist(key)) > 1:
                        return JsonResponse(
                            {"detail": f"Paramètre de requête dupliqué non autorisé : '{key}'."},
                            status=400,
                        )

            # 4. Rate Limiting global + règles strictes anti-brute-force (auth / OTP / 2FA / suivi)
            if not getattr(settings, "TESTING", False):
                ip = _get_client_ip(request)
                if not _check_rate_bucket(f"global:{ip}", GLOBAL_RATE_LIMIT_MAX, GLOBAL_RATE_LIMIT_WINDOW_SEC):
                    resp = JsonResponse(
                        {"detail": "Trop de requêtes. Veuillez patienter quelques instants."},
                        status=429,
                    )
                    resp["Retry-After"] = str(int(GLOBAL_RATE_LIMIT_WINDOW_SEC))
                    return resp

                clean_path = path.rstrip("/")
                if request.method == "POST" and clean_path in SENSITIVE_RATE_LIMITS:
                    lim, win = SENSITIVE_RATE_LIMITS[clean_path]
                    if not _check_rate_bucket(f"ep:{clean_path}:{ip}", lim, win):
                        resp = JsonResponse(
                            {"detail": "Trop de tentatives. Veuillez réessayer dans 5 minutes."},
                            status=429,
                        )
                        resp["Retry-After"] = str(int(win))
                        return resp

        response = self.get_response(request)

        # Détection de pics d'erreurs 401/403/429/500 (supervision temps réel)
        if is_api and response.status_code in (401, 403, 429, 500) and not getattr(settings, "TESTING", False):
            _track_error_spike(response.status_code, path, _get_client_ip(request))

        # 5. En-têtes de sécurité HTTP systématiques
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response["X-Permitted-Cross-Domain-Policies"] = "none"

        if is_api and not path.startswith("/api/v1/docs"):
            response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"

        for prefix in PRIVATE_STUDIO_PREFIXES:
            if path.startswith(prefix):
                response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                break

        is_sensitive = False
        for prefix in SENSITIVE_NOSTORE_PREFIXES:
            if path.startswith(prefix):
                response["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
                response["Pragma"] = "no-cache"
                is_sensitive = True
                break

        # Cache HTTP court + stale-while-revalidate sur les GET catalogue publics (fluidité instantanée)
        if (
            is_api
            and not is_sensitive
            and request.method == "GET"
            and response.status_code == 200
            and "Cache-Control" not in response
            and not request.META.get("HTTP_AUTHORIZATION")
        ):
            response["Cache-Control"] = "public, max-age=30, stale-while-revalidate=120"

        return response
