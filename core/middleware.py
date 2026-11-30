"""Middleware Anti-Bot & Durcissement Sécurité ETSLE.

- Bloque instantanément (HTTP 404, 0 requête SQL) les sondes automatisées de robots
  ciblant les chemins d'administration standards (/admin, /wp-admin, /api/v1/admin, etc.).
- Ajoute X-Robots-Tag: noindex, nofollow, noarchive sur les routes du studio secret.
- Ajoute les en-têtes de sécurité modernes sur toutes les réponses.
"""

from django.http import HttpResponseNotFound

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

PRIVATE_STUDIO_PREFIXES = (
    "/vault-estle-x9k",
    "/api/v1/v-ctrl-x9k",
    "/api/v1/auth/v-ctrl-x9k",
)


class EstleSecurityShieldMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path.lower()

        for prefix in BLOCKED_BOT_PREFIXES:
            if path == prefix or path.startswith(prefix + "/"):
                resp = HttpResponseNotFound("Not Found")
                resp["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                return resp

        response = self.get_response(request)
        response["X-Content-Type-Options"] = "nosniff"
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"

        for prefix in PRIVATE_STUDIO_PREFIXES:
            if path.startswith(prefix):
                response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                response["Cache-Control"] = "no-store, private"
                break

        return response
