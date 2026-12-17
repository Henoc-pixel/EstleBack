"""
Chiffrement au repos des secrets applicatifs ETSLE (ex: totp_secret 2FA).
- Utilise Fernet (AES-128-CBC + HMAC-SHA256) avec clé dédiée TOTP_ENCRYPTION_KEY
  (ou clé dérivée SHA-256 de SECRET_KEY) si `cryptography` est installé.
- Fallback authentifié (IV aléatoire 16 octets + keystream HMAC-SHA256 + tag HMAC)
  sans dépendance externe, préfixé `enc:v1:` pour transparence et compatibilité ascendante.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from django.conf import settings

ENC_PREFIX_FERNET = "enc:f1:"
ENC_PREFIX_HMAC = "enc:h1:"


def _get_master_key_bytes() -> bytes:
    raw = (os.getenv("TOTP_ENCRYPTION_KEY") or "").strip()
    if raw:
        return hashlib.sha256(raw.encode("utf-8")).digest()
    return hashlib.sha256(f"etsle-totp-at-rest:{settings.SECRET_KEY}".encode("utf-8")).digest()


def _get_fernet():
    try:
        from cryptography.fernet import Fernet

        key_b64 = base64.urlsafe_b64encode(_get_master_key_bytes())
        return Fernet(key_b64)
    except ImportError:
        return None


def encrypt_secret(plaintext: str) -> str:
    val = (plaintext or "").strip()
    if not val:
        return ""
    if val.startswith(ENC_PREFIX_FERNET) or val.startswith(ENC_PREFIX_HMAC):
        return val

    f = _get_fernet()
    if f is not None:
        token = f.encrypt(val.encode("utf-8")).decode("ascii")
        return f"{ENC_PREFIX_FERNET}{token}"

    # Fallback authentifié : IV 16 bytes + keystream HMAC-SHA256 + tag HMAC-SHA256
    key = _get_master_key_bytes()
    iv = os.urandom(16)
    pt = val.encode("utf-8")
    stream = bytearray()
    counter = 0
    while len(stream) < len(pt):
        block = hmac.new(key, iv + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        stream.extend(block)
        counter += 1
    ct = bytes(a ^ b for a, b in zip(pt, stream[: len(pt)]))
    tag = hmac.new(key, b"tag:" + iv + ct, hashlib.sha256).digest()[:16]
    blob = base64.urlsafe_b64encode(iv + ct + tag).decode("ascii")
    return f"{ENC_PREFIX_HMAC}{blob}"


def decrypt_secret(stored: str) -> str:
    val = (stored or "").strip()
    if not val:
        return ""

    if val.startswith(ENC_PREFIX_FERNET):
        f = _get_fernet()
        if f is None:
            return ""
        try:
            return f.decrypt(val[len(ENC_PREFIX_FERNET) :].encode("ascii")).decode("utf-8")
        except Exception:
            return ""

    if val.startswith(ENC_PREFIX_HMAC):
        try:
            key = _get_master_key_bytes()
            raw = base64.urlsafe_b64decode(val[len(ENC_PREFIX_HMAC) :].encode("ascii"))
            if len(raw) < 33:
                return ""
            iv, ct, tag = raw[:16], raw[16:-16], raw[-16:]
            expected = hmac.new(key, b"tag:" + iv + ct, hashlib.sha256).digest()[:16]
            if not hmac.compare_digest(tag, expected):
                return ""
            stream = bytearray()
            counter = 0
            while len(stream) < len(ct):
                block = hmac.new(key, iv + counter.to_bytes(4, "big"), hashlib.sha256).digest()
                stream.extend(block)
                counter += 1
            return bytes(a ^ b for a, b in zip(ct, stream[: len(ct)])).decode("utf-8")
        except Exception:
            return ""

    # Compatibilité ascendante avec les anciens secrets en clair en BDD
    return val
