# =============================================================================
# ETSLE Backend — Image Docker Production (Django ASGI + Uvicorn)
# =============================================================================
FROM python:3.12.9-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dépendances système minimales (PostgreSQL client + Pillow)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev \
    gcc \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install -r /app/requirements.txt uvicorn[standard] whitenoise gunicorn redis cryptography

COPY . /app

# Utilisateur non-root pour la sécurité en production
RUN addgroup --system etsle && adduser --system --ingroup etsle etsle \
    && mkdir -p /app/staticfiles /app/media \
    && chown -R etsle:etsle /app

USER etsle

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/v1/health || exit 1

CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py collectstatic --noinput && uvicorn core.asgi:application --host 0.0.0.0 --port 8000 --workers 4"]
