import os
from django.contrib import admin
from django.urls import path
from django.conf import settings
from django.conf.urls.static import static
from .api import api

DJANGO_ADMIN_PATH = os.getenv("DJANGO_ADMIN_PATH", "vault-estle-x9k").strip("/")

urlpatterns = [
    path(f"{DJANGO_ADMIN_PATH}/", admin.site.urls),
    path("api/v1/", api.urls),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
