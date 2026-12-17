"""
Diagnostic sécurité temps réel ETSLE (local & production).
Usage : python manage.py security_status
"""

import os
from django.conf import settings
from django.core.management.base import BaseCommand

from core.crypto import ENC_PREFIX_FERNET, decrypt_secret, encrypt_secret
from core.middleware import _get_redis_client


class Command(BaseCommand):
    help = "Affiche l'état réel de toutes les protections de sécurité ETSLE."

    def handle(self, *args, **options):
        self.stdout.write("=== DIAGNOSTIC SÉCURITÉ ETSLE ===")

        # 1. Chiffrement TOTP Fernet
        probe = encrypt_secret("ETSLE-PROBE-SECRET")
        fernet_ok = probe.startswith(ENC_PREFIX_FERNET) and decrypt_secret(probe) == "ETSLE-PROBE-SECRET"
        has_dedicated_key = bool((os.getenv("TOTP_ENCRYPTION_KEY") or "").strip())
        self.stdout.write(
            f"[{'OK' if fernet_ok else 'FALLBACK'}] Chiffrement 2FA au repos : "
            f"{'Fernet AES-128-CBC + HMAC-SHA256' if fernet_ok else 'Fallback HMAC'} "
            f"(clé dédiée TOTP_ENCRYPTION_KEY={'OUI' if has_dedicated_key else 'NON'})"
        )

        # 2. Redis Rate Limiting
        rcli = _get_redis_client()
        redis_url = (os.getenv("REDIS_URL") or "").strip()
        if rcli is not None:
            self.stdout.write("[OK] Rate Limiting distribué : REDIS ACTIF & CONNECTÉ")
        elif redis_url:
            self.stdout.write("[WARN] Rate Limiting : REDIS_URL défini mais serveur injoignable (fallback mémoire)")
        else:
            self.stdout.write("[LOCAL] Rate Limiting : Mémoire locale (ajoutez REDIS_URL pour le mode distribué)")

        # 3. Cloudflare Turnstile
        ts_secret = (os.getenv("TURNSTILE_SECRET_KEY") or "").strip()
        if ts_secret == "1x0000000000000000000000000000000AA":
            self.stdout.write("[OK-DEV] Cloudflare Turnstile : ACTIF (clé de test officielle Cloudflare)")
        elif ts_secret:
            self.stdout.write("[OK-PROD] Cloudflare Turnstile : ACTIF (clé de production)")
        else:
            self.stdout.write("[INACTIF] Cloudflare Turnstile : TURNSTILE_SECRET_KEY non défini")

        # 4. Sentry
        sentry_dsn = (os.getenv("SENTRY_DSN") or "").strip()
        if sentry_dsn:
            self.stdout.write("[OK] Supervision Sentry : ACTIF (SENTRY_DSN configuré)")
        else:
            self.stdout.write("[LOCAL] Supervision Sentry : SENTRY_DSN non défini (alertes logs locaux uniquement)")

        # 5. Paiements & Debug
        wave_sec = bool((os.getenv("WAVE_WEBHOOK_SECRET") or "").strip())
        cinet_key = bool((os.getenv("CINETPAY_API_KEY") or "").strip())
        self.stdout.write(
            f"[INFO] Mode Django : {'DEV (DEBUG=True)' if settings.DEBUG else 'PRODUCTION (DEBUG=False)'} | "
            f"Wave Webhook={'PROD' if wave_sec else 'SANDBOX'} | CinetPay={'PROD' if cinet_key else 'SANDBOX'}"
        )
