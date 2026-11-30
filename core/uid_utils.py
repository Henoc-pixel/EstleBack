"""Utilitaires UUID (uid) haute performance pour l'API ETSLE.

Garantit qu'aucun identifiant séquentiel entier (PK) n'est exposé ni accepté dans l'API,
et retourne proprement une erreur HTTP 404 si un UUID est malformé ou introuvable.
"""

import uuid
from typing import Optional, Type, TypeVar
from django.db.models import Model
from ninja.errors import HttpError

T = TypeVar("T", bound=Model)


def parse_uuid(value: str, detail: str = "Identifiant invalide.") -> uuid.UUID:
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, AttributeError, TypeError):
        raise HttpError(404, detail)


def get_by_uid(
    model: Type[T],
    uid_str: str,
    detail: str = "Ressource introuvable.",
    queryset=None,
    **extra_filters,
) -> T:
    parsed = parse_uuid(uid_str, detail=detail)
    qs = queryset if queryset is not None else model.objects.all()
    obj = qs.filter(uid=parsed, **extra_filters).first()
    if obj is None:
        raise HttpError(404, detail)
    return obj


def get_optional_by_uid(
    model: Type[T],
    uid_str: Optional[str],
    **extra_filters,
) -> Optional[T]:
    if not uid_str:
        return None
    try:
        parsed = uuid.UUID(str(uid_str).strip())
    except (ValueError, AttributeError, TypeError):
        return None
    return model.objects.filter(uid=parsed, **extra_filters).first()
