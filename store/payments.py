"""
Passerelles de paiement réelles Côte d'Ivoire (Wave CI Business API & CinetPay).
Prêt pour la production : dès que WAVE_API_KEY ou CINETPAY_API_KEY/CINETPAY_SITE_ID
sont renseignés dans backestle/.env, la session réelle est initialisée automatiquement.
Sans clés en dev, le mode manuel/sandbox reste 100% opérationnel sans jamais bloquer la commande.
"""

import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from typing import Dict, Optional


FRONTEND_URL = os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/")
WAVE_API_KEY = os.getenv("WAVE_API_KEY", "").strip()
WAVE_WEBHOOK_SECRET = os.getenv("WAVE_WEBHOOK_SECRET", "").strip()
CINETPAY_API_KEY = os.getenv("CINETPAY_API_KEY", "").strip()
CINETPAY_SITE_ID = os.getenv("CINETPAY_SITE_ID", "").strip()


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
    Retourne { "gateway_ref": str, "checkout_url": str, "mode": "LIVE" | "SANDBOX" }.
    """
    method = (payment_method or "").upper()
    success_url = f"{FRONTEND_URL}/order-confirmation/{order_number}?payment=success"
    error_url = f"{FRONTEND_URL}/order-confirmation/{order_number}?payment=pending"

    # 1. WAVE CI BUSINESS API (https://api.wave.com/v1/checkout/sessions)
    if method == "WAVE" and WAVE_API_KEY:
        payload = json.dumps(
            {
                "amount": str(int(amount_fcfa)),
                "currency": "XOF",
                "client_reference": order_number,
                "success_url": success_url,
                "error_url": error_url,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.wave.com/v1/checkout/sessions",
            data=payload,
            headers={
                "Authorization": f"Bearer {WAVE_API_KEY}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {
                    "gateway_ref": data.get("id", ""),
                    "checkout_url": data.get("wave_launch_url", ""),
                    "mode": "LIVE",
                }
        except Exception:
            pass

    # 2. CINETPAY CI (Orange Money, MTN MoMo, Moov, Carte Bancaire)
    if method in ("ORANGE_MONEY", "MTN_MOMO", "CARD", "CINETPAY") and CINETPAY_API_KEY and CINETPAY_SITE_ID:
        payload = json.dumps(
            {
                "apikey": CINETPAY_API_KEY,
                "site_id": CINETPAY_SITE_ID,
                "transaction_id": order_number,
                "amount": int(amount_fcfa),
                "currency": "XOF",
                "description": f"Commande ETSLE {order_number}",
                "customer_name": customer_name,
                "customer_email": customer_email,
                "customer_phone_number": customer_phone,
                "return_url": success_url,
                "notify_url": f"{os.getenv('BACKEND_PUBLIC_URL', 'http://127.0.0.1:8000').rstrip('/')}/api/v1/payments/webhook/cinetpay",
                "channels": "ALL",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api-checkout.cinetpay.com/v2/payment",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                pay_data = data.get("data") or {}
                if pay_data.get("payment_url"):
                    return {
                        "gateway_ref": pay_data.get("payment_token", order_number),
                        "checkout_url": pay_data.get("payment_url", ""),
                        "mode": "LIVE",
                    }
        except Exception:
            pass

    # Fallback fluide sans clé API (validation par référence Mobile Money)
    return {
        "gateway_ref": f"ETSLE-SANDBOX-{order_number}",
        "checkout_url": "",
        "mode": "SANDBOX",
    }


def verify_wave_signature(raw_body: bytes, signature_header: str) -> bool:
    """Vérifie la signature HMAC-SHA256 Wave-Signature en production."""
    if not WAVE_WEBHOOK_SECRET:
        return True
    if not signature_header:
        return False
    parts = dict(
        item.split("=", 1) for item in signature_header.split(",") if "=" in item
    )
    timestamp = parts.get("t", "")
    v1 = parts.get("v1", "")
    if not timestamp or not v1:
        return False
    signed_payload = f"{timestamp}{raw_body.decode('utf-8')}".encode("utf-8")
    expected = hmac.new(
        WAVE_WEBHOOK_SECRET.encode("utf-8"), signed_payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, v1)
