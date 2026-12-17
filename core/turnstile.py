"""
Vérification serveur Cloudflare Turnstile (anti-bot sans friction sur login, checkout, contact).
Actif automatiquement dès que TURNSTILE_SECRET_KEY est défini dans .env.
En développement local sans clé, la vérification laisse passer sans bloquer le workflow.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request


def verify_turnstile_token(token: str, remote_ip: str = "") -> bool:
    if "test" in sys.argv:
        return True
    secret = (os.getenv("TURNSTILE_SECRET_KEY") or "").strip()
    if not secret:
        return True
    clean_token = (token or "").strip()
    if not clean_token:
        return False

    form = {"secret": secret, "response": clean_token}
    if remote_ip:
        form["remoteip"] = remote_ip
    encoded = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(
        "https://challenges.cloudflare.com/turnstile/v0/siteverify",
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("success"))
    except Exception:
        return False
