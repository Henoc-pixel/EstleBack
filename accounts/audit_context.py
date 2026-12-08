"""Contexte d'audit ETSLE : capture automatique de la requête (IP, navigateur, route)
et des modifications réelles en base (créé / modifié / supprimé, avant → après).

- Un middleware ouvre un contexte par requête d'administration (méthodes d'écriture).
- Des signaux Django (pre_save / post_save / post_delete) y accumulent les changements
  de chaque objet des apps `accounts` et `store`.
- `record_audit()` consomme ce contexte pour écrire une entrée d'audit complète.
"""

import contextvars
import datetime
import decimal
import hashlib
import json
import uuid
from asgiref.sync import iscoroutinefunction
from django.db.models.signals import post_delete, post_save, pre_save
from django.utils.decorators import sync_and_async_middleware

_ctx: contextvars.ContextVar = contextvars.ContextVar("estle_audit_ctx", default=None)

TRACKED_APPS = {"accounts", "store"}
EXCLUDED_MODELS = {"AuditLog", "Notification", "PasswordResetToken"}
SKIP_FIELDS = {"id", "uid", "created_at", "updated_at", "last_login", "date_joined"}
SECRET_FIELDS = {"password", "totp_secret", "backup_codes"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MAX_CHANGES = 25
MAX_FIELDS = 40
MAX_VALUE_LEN = 500


def _client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.META.get("REMOTE_ADDR", "") or "")[:64]


def _begin(request):
    path = request.path or ""
    tracking = request.method not in SAFE_METHODS and (
        "v-ctrl-x9k" in path or "/auth/" in path
    )
    ctx = {
        "track": tracking,
        "changes": [],
        "request": {
            "request_id": uuid.uuid4().hex[:12].upper(),
            "ip_address": _client_ip(request),
            "user_agent": (request.META.get("HTTP_USER_AGENT", "") or "")[:300],
            "method": request.method,
            "path": path[:255],
            "host": (request.META.get("HTTP_HOST", "") or "")[:120],
            "origin": (request.META.get("HTTP_ORIGIN", "") or "")[:200],
            "language": (request.META.get("HTTP_ACCEPT_LANGUAGE", "") or "")[:60],
        },
    }
    return _ctx.set(ctx)


def _end(token) -> None:
    try:
        _ctx.reset(token)
    except ValueError:
        _ctx.set(None)


@sync_and_async_middleware
def AuditContextMiddleware(get_response):
    if iscoroutinefunction(get_response):

        async def middleware(request):
            token = _begin(request)
            try:
                return await get_response(request)
            finally:
                _end(token)

    else:

        def middleware(request):
            token = _begin(request)
            try:
                return get_response(request)
            finally:
                _end(token)

    return middleware


def consume_context() -> tuple[dict, list]:
    """Retourne (infos requête, changements accumulés) et vide la file des changements."""
    ctx = _ctx.get()
    if not ctx:
        return {}, []
    changes = list(ctx["changes"])
    ctx["changes"].clear()
    return dict(ctx["request"]), changes


def _safe(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= MAX_VALUE_LEN else value[:MAX_VALUE_LEN] + "…"
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (decimal.Decimal, uuid.UUID)):
        return str(value)
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        raw = str(value)
    return raw if len(raw) <= MAX_VALUE_LEN else raw[:MAX_VALUE_LEN] + "…"


def _snapshot(instance) -> dict:
    snap = {}
    for f in instance._meta.concrete_fields:
        if f.attname in SKIP_FIELDS:
            continue
        raw = f.value_from_object(instance)
        if f.attname in SECRET_FIELDS:
            digest = hashlib.sha256(str(raw).encode("utf-8")).hexdigest()[:10]
            snap[f.attname] = f"__secret__:{digest}"
        else:
            snap[f.attname] = _safe(raw)
    return snap


def _labels(instance) -> dict:
    return {f.attname: str(f.verbose_name).capitalize() for f in instance._meta.concrete_fields}


def _is_tracked(sender) -> bool:
    return (
        sender._meta.app_label in TRACKED_APPS
        and sender.__name__ not in EXCLUDED_MODELS
    )


def _active_ctx():
    ctx = _ctx.get()
    if ctx and ctx.get("track"):
        return ctx
    return None


def _display_value(attname: str, value):
    if isinstance(value, str) and value.startswith("__secret__:"):
        return "[masqué]"
    return value


def _push(ctx, entry: dict) -> None:
    if len(ctx["changes"]) < MAX_CHANGES:
        ctx["changes"].append(entry)


def _object_label(instance) -> str:
    try:
        return str(instance)[:160]
    except Exception:
        return f"{instance.__class__.__name__} #{instance.pk}"


def _on_pre_save(sender, instance, **kwargs):
    if not _is_tracked(sender):
        return
    if not _active_ctx():
        return
    if instance.pk and not instance._state.adding:
        try:
            old = sender._base_manager.filter(pk=instance.pk).first()
            instance._audit_before = _snapshot(old) if old else None
        except Exception:
            instance._audit_before = None
    else:
        instance._audit_before = None


def _on_post_save(sender, instance, created, **kwargs):
    if not _is_tracked(sender):
        return
    ctx = _active_ctx()
    if not ctx:
        return
    try:
        after = _snapshot(instance)
        labels = _labels(instance)
        fields = []
        if created:
            operation = "created"
            for attname, value in after.items():
                if value in (None, "", [], {}, "[]", "{}") or value is False:
                    continue
                fields.append(
                    {
                        "field": attname,
                        "label": labels.get(attname, attname),
                        "before": None,
                        "after": _display_value(attname, value),
                    }
                )
        else:
            operation = "updated"
            before = getattr(instance, "_audit_before", None) or {}
            for attname, value in after.items():
                if attname in before and before[attname] == value:
                    continue
                fields.append(
                    {
                        "field": attname,
                        "label": labels.get(attname, attname),
                        "before": _display_value(attname, before.get(attname)),
                        "after": _display_value(attname, value),
                    }
                )
            if not fields:
                return
        _push(
            ctx,
            {
                "model": sender.__name__,
                "model_label": str(sender._meta.verbose_name).capitalize(),
                "object_id": str(getattr(instance, "uid", None) or instance.pk),
                "object_label": _object_label(instance),
                "operation": operation,
                "fields": fields[:MAX_FIELDS],
            },
        )
    except Exception:
        return


def _on_post_delete(sender, instance, **kwargs):
    if not _is_tracked(sender):
        return
    ctx = _active_ctx()
    if not ctx:
        return
    try:
        before = _snapshot(instance)
        labels = _labels(instance)
        fields = [
            {
                "field": attname,
                "label": labels.get(attname, attname),
                "before": _display_value(attname, value),
                "after": None,
            }
            for attname, value in before.items()
            if value not in (None, "", [], {}, "[]", "{}") and value is not False
        ]
        _push(
            ctx,
            {
                "model": sender.__name__,
                "model_label": str(sender._meta.verbose_name).capitalize(),
                "object_id": str(getattr(instance, "uid", None) or instance.pk),
                "object_label": _object_label(instance),
                "operation": "deleted",
                "fields": fields[:MAX_FIELDS],
            },
        )
    except Exception:
        return


def connect_signals() -> None:
    pre_save.connect(_on_pre_save, dispatch_uid="estle_audit_pre_save")
    post_save.connect(_on_post_save, dispatch_uid="estle_audit_post_save")
    post_delete.connect(_on_post_delete, dispatch_uid="estle_audit_post_delete")
