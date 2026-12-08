import datetime
import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from ninja.errors import HttpError
from ninja.security import HttpBearer
from .models import AuditLog
from .audit_context import consume_context

User = get_user_model()
JWT_ALGORITHM = "HS256"


def create_token(
    user_id: int,
    token_type: str = "access",
    expires_delta: datetime.timedelta | None = None,
) -> str:
    if expires_delta is None:
        if token_type == "access":
            expires_delta = datetime.timedelta(hours=12)
        elif token_type == "2fa_temp":
            expires_delta = datetime.timedelta(minutes=5)
        else:
            expires_delta = datetime.timedelta(days=14)

    now = datetime.datetime.now(datetime.timezone.utc)
    payload = {
        "user_id": user_id,
        "token_type": token_type,
        "exp": now + expires_delta,
        "iat": now,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return None


def require_permission(user, perm_code: str) -> None:
    if not user or not user.has_estle_perm(perm_code):
        raise HttpError(403, f"Permission requise : {perm_code}")


async def _build_actor_snapshot(actor) -> dict:
    if not getattr(actor, "id", None):
        return {"email": "system", "kind": "SYSTEM"}
    role_name = ""
    role_code = ""
    role_id = getattr(actor, "role_id", None)
    if role_id:
        try:
            from .models import StaffRole

            role = await StaffRole.objects.filter(id=role_id).afirst()
            if role:
                role_name, role_code = role.name, role.code
        except Exception:
            pass
    full_name = f"{getattr(actor, 'first_name', '')} {getattr(actor, 'last_name', '')}".strip()
    return {
        "id": actor.id,
        "uid": str(getattr(actor, "uid", "") or ""),
        "email": getattr(actor, "email", ""),
        "full_name": full_name,
        "phone_number": getattr(actor, "phone_number", ""),
        "job_title": getattr(actor, "job_title", ""),
        "account_type": getattr(actor, "account_type", ""),
        "role_name": role_name,
        "role_code": role_code,
        "is_superuser": bool(getattr(actor, "is_superuser", False)),
        "is_staff": bool(getattr(actor, "is_staff", False)),
        "is_2fa_enabled": bool(getattr(actor, "is_2fa_enabled", False)),
        "city": getattr(actor, "default_city", ""),
        "commune": getattr(actor, "default_commune", ""),
        "address": getattr(actor, "default_address", ""),
    }


async def _build_subject_snapshot(target_type: str, target_id: str, changes: list, actor) -> dict | None:
    """Coordonnées de la personne concernée par l'opération (compte client / collaborateur)."""
    if target_type != "User":
        return None
    user = None
    try:
        if target_id.isdigit():
            user = await User.objects.filter(id=int(target_id)).afirst()
        else:
            user = await User.objects.filter(uid=target_id).afirst()
    except Exception:
        user = None
    if user:
        return {
            "id": user.id,
            "uid": str(user.uid),
            "email": user.email,
            "full_name": f"{user.first_name} {user.last_name}".strip(),
            "phone_number": user.phone_number,
            "account_type": user.account_type,
            "job_title": user.job_title,
            "city": user.default_city,
            "commune": user.default_commune,
            "address": user.default_address,
            "is_active": user.is_active,
            "status": "EXISTANT",
        }
    for entry in changes:
        if entry.get("model") == "CustomUser" and entry.get("operation") == "deleted":
            values = {f["field"]: f["before"] for f in entry.get("fields", [])}
            return {
                "uid": entry.get("object_id"),
                "email": values.get("email", ""),
                "full_name": f"{values.get('first_name', '')} {values.get('last_name', '')}".strip(),
                "phone_number": values.get("phone_number", ""),
                "account_type": values.get("account_type", ""),
                "job_title": values.get("job_title", ""),
                "city": values.get("default_city", ""),
                "commune": values.get("default_commune", ""),
                "address": values.get("default_address", ""),
                "status": "SUPPRIME",
            }
    return None


async def record_audit(
    actor,
    action: str,
    summary: str,
    target_type: str = "",
    target_id: str = "",
    metadata: dict | None = None,
) -> None:
    try:
        target_type = target_type or ""
        target_id = str(target_id) if target_id else ""
        summary = summary or ""
        # Tolérance : certains appels historiques passent (action, type, id, résumé)
        if (
            target_id
            and (len(target_id) > 64 or " " in target_id)
            and " " not in summary
            and len(summary) <= 60
        ):
            summary, target_type, target_id = target_id, summary, target_type

        request_info, changes = consume_context()
        actor_snapshot = await _build_actor_snapshot(actor)
        subject = await _build_subject_snapshot(target_type, target_id, changes, actor)

        full_metadata = {
            "schema_version": 2,
            "actor": actor_snapshot,
            "request": request_info,
            "subject": subject,
            "changes": changes,
            "extra": metadata or {},
        }
        await AuditLog.objects.acreate(
            actor=actor if getattr(actor, "id", None) else None,
            actor_email=getattr(actor, "email", "") or "system",
            action=action,
            target_type=target_type[:60],
            target_id=target_id[:64],
            summary=summary[:300],
            metadata=full_metadata,
        )
    except Exception:
        pass


async def create_notification(
    audience: str,
    title: str,
    message: str,
    category: str = "SYSTEM",
    link: str = "",
    recipient_id: Optional[int] = None,
    required_permission: str = "",
):
    from .models import Notification

    try:
        await Notification.objects.acreate(
            audience=audience,
            recipient_id=recipient_id,
            required_permission=required_permission,
            category=category,
            title=title[:180],
            message=message,
            link=link[:255],
        )
    except Exception:
        pass


class AsyncAuthBearer(HttpBearer):
    async def authenticate(self, request, token: str):
        payload = decode_token(token)
        if not payload or payload.get("token_type") != "access":
            return None
        user_id = payload.get("user_id")
        try:
            user = await User.objects.select_related("role").aget(id=user_id, is_active=True)
            request.user = user
            return user
        except User.DoesNotExist:
            return None


class AsyncAdminAuthBearer(HttpBearer):
    async def authenticate(self, request, token: str):
        payload = decode_token(token)
        if not payload or payload.get("token_type") != "access":
            return None
        user_id = payload.get("user_id")
        try:
            user = await User.objects.select_related("role").aget(id=user_id, is_active=True)
            if not (user.is_staff or user.is_superuser or user.account_type == "COLLABORATOR"):
                return None
            request.user = user
            return user
        except User.DoesNotExist:
            return None
