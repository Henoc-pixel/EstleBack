"""
Passerelle de paiement unique ETSLE : Jèko Partner API (https://api.jeko.africa).
Couvre :
- Côte d'Ivoire / UEMOA : Wave, Orange Money, MTN MoMo, Moov Money, Djamo, QR PI-SPI
- International (Europe, USA, Canada, Monde) : Cartes Visa / Mastercard (3D Secure)

Prêt pour la production : dès que JEKO_API_KEY, JEKO_API_KEY_ID et JEKO_STORE_ID
sont renseignés dans backestle/.env, la session réelle est initialisée automatiquement.
Sans clés en dev local, le mode SANDBOX reste 100 % opérationnel sans bloquer la commande.
"""

import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Dict, Optional
from django.conf import settings


# Correspondance codes ETSLE -> paymentMethod officiel Jèko Partner API
JEKO_METHOD_MAP = {
    "WAVE": "wave",
    "ORANGE_MONEY": "orange",
    "MTN_MOMO": "mtn",
    "MOOV_MONEY": "moov",
    "DJAMO": "djamo",
    "CARD": "jeko",
    "JEKO": "jeko",
}


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or default).strip()


def is_jeko_configured() -> bool:
    return bool(
        _env("JEKO_API_KEY")
        and _env("JEKO_API_KEY_ID")
        and _env("JEKO_STORE_ID")
    )


def init_payment_session(
    *,
    payment_method: str,
    order_number: str,
    amount_fcfa: int,
    customer_name: str,
    customer_email: str,
    customer_phone: str,
) -> Dict[str, Optional[str]]:
    """
    Initialise une demande de paiement Jèko via POST /partner_api/payment_requests.
    Retourne { "gateway_ref": str, "checkout_url": str, "mode": "LIVE" | "SANDBOX" }.
    """
    method = (payment_method or "").upper().strip()
    frontend_url = _env("FRONTEND_URL", "http://localhost:3000").rstrip("/")
    success_url = f"{frontend_url}/order-confirmation/{order_number}?payment=success"
    error_url = f"{frontend_url}/order-confirmation/{order_number}?payment=pending"

    api_key = _env("JEKO_API_KEY")
    api_key_id = _env("JEKO_API_KEY_ID")
    store_id = _env("JEKO_STORE_ID")
    base_url = _env("JEKO_API_BASE_URL", "https://api.jeko.africa").rstrip("/")

    # Paiement à la livraison (aucun appel passerelle en ligne)
    if method in ("COD", "CASH_ON_DELIVERY"):
        return {
            "gateway_ref": f"ETSLE-COD-{order_number}",
            "checkout_url": "",
            "mode": "SANDBOX",
        }

    if api_key and api_key_id and store_id:
        jeko_method = JEKO_METHOD_MAP.get(method, "jeko")
        amount_cents = max(100, int(amount_fcfa) * 100)

        payload = json.dumps(
            {
                "storeId": store_id,
                "amountCents": amount_cents,
                "currency": "XOF",
                "reference": order_number,
                "paymentDetails": {
                    "type": "redirect",
                    "data": {
                        "paymentMethod": jeko_method,
                        "successUrl": success_url,
                        "errorUrl": error_url,
                    },
                },
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"{base_url}/partner_api/payment_requests",
            data=payload,
            headers={
                "X-API-KEY": api_key,
                "X-API-KEY-ID": api_key_id,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                redirect_url = (
                    data.get("redirectUrl")
                    or data.get("redirect_url")
                    or data.get("url")
                    or ""
                )
                gateway_ref = str(data.get("id") or data.get("reference") or order_number)
                if redirect_url:
                    return {
                        "gateway_ref": gateway_ref,
                        "checkout_url": redirect_url,
                        "mode": "LIVE",
                    }
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError, TimeoutError) as exc:
            if not settings.DEBUG and "test" not in sys.argv:
                raise RuntimeError(
                    "Passerelle de paiement Jèko momentanément indisponible. Veuillez réessayer."
                ) from exc

    # En production (DEBUG=False), ne jamais simuler un paiement validé si Jèko est absent ou en erreur
    if not settings.DEBUG and "test" not in sys.argv:
        raise RuntimeError(
            "Passerelle de paiement Jèko non configurée en production."
        )

    # Fallback fluide uniquement en développement local (DEBUG=True)
    return {
        "gateway_ref": f"ETSLE-JEKO-SANDBOX-{order_number}",
        "checkout_url": "",
        "mode": "SANDBOX",
    }


def verify_jeko_signature(raw_body: bytes, signature_header: str) -> bool:
    """
    Vérifie la signature HMAC-SHA256 transmise dans l'en-tête `Jeko-Signature`.
    En production (DEBUG=False), rejette systématiquement tout webhook non signé
    ou si JEKO_WEBHOOK_SECRET n'est pas configuré.
    """
    secret = _env("JEKO_WEBHOOK_SECRET")
    if not secret:
        from django.conf import settings

        return bool(getattr(settings, "DEBUG", False))

    sig = (signature_header or "").strip()
    if not sig:
        return False

    # Supporter le format hex brut ou préfixé (ex: "sha256=<hex>" ou "v1=<hex>")
    if sig.lower().startswith("sha256="):
        sig = sig.split("=", 1)[1].strip()
    elif "," in sig and "v1=" in sig:
        parts = dict(
            item.strip().split("=", 1) for item in sig.split(",") if "=" in item
        )
        sig = parts.get("v1", "").strip()

    if not sig:
        return False

    expected = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected.lower(), sig.lower())
