from django.conf import settings
from ninja import NinjaAPI
from accounts.api import router as accounts_router
from store.api import router as store_router

api = NinjaAPI(
    title="ETSLE — OFFICIAL WEBSITE ('The Art of Being Different.') API",
    version="1.0.0",
    description="API 100% Async/ASGI (Django Ninja + Pydantic v2) — Maison Gothic Streetwear Abidjan, Côte d'Ivoire.",
    docs_url="/docs" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)


@api.get("/health", tags=["Système"])
async def health_check(request):
    return {
        "status": "ok",
        "house": "ETSLE — The Art of Being Different.",
        "origin": "Abidjan, Côte d'Ivoire",
        "currency": "FCFA",
    }


api.add_router("/auth", accounts_router)
api.add_router("/", store_router)
