import hashlib
import json
import os
import secrets
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from typing import List, Optional
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Q, Sum
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.text import slugify
from ninja import Router, Schema
from ninja.errors import HttpError
from core.crypto import decrypt_secret, encrypt_secret
from core.mailer import (
    fire_and_forget_email,
    render_admin_security_alert_email,
    render_otp_verification_email,
    render_password_reset_email,
    render_welcome_email,
    resolve_public_site_url,
    send_brevo_email,
    send_or_defer_email,
)
from core.turnstile import verify_turnstile_token
from core.uid_utils import parse_uuid
from store.models import Order, Product, ProductReview, ProductVariant, WishlistItem
from .auth_helpers import (
    AsyncAdminAuthBearer,
    AsyncAuthBearer,
    REFRESH_COOKIE_NAME,
    clear_auth_cookies,
    create_notification,
    create_token,
    decode_token,
    record_audit,
    require_permission,
    set_auth_cookies,
)
from .models import (
    ALL_PERMISSION_CODES,
    ALL_PERMISSIONS,
    AuditLog,
    CustomerAddress,
    EmailVerificationCode,
    Notification,
    RefreshTokenRecord,
    StaffRole,
)
from .schemas import (
    AddressOutSchema,
    AddressWriteSchema,
    AuditLogOutSchema,
    ChangePasswordSchema,
    CollaboratorCreateSchema,
    CollaboratorUpdateSchema,
    CustomerSummarySchema,
    GoogleAuthSchema,
    LoginSchema,
    NotificationListOutSchema,
    RegisterSchema,
    RoleOutSchema,
    RoleWriteSchema,
    SendVerificationCodeSchema,
    TokenResponseSchema,
    TwoFactorCodeSchema,
    TwoFactorDisableSchema,
    TwoFactorVerifyLoginSchema,
    UpdateProfileSchema,
    UserOutSchema,
)
from .totp import (
    build_otpauth_uri,
    generate_backup_codes,
    generate_totp_secret,
    verify_totp_code,
)

User = get_user_model()
router = Router(tags=["Authentification, RBAC, 2FA & Équipe ETSLE"])


def _serialize_user(user) -> dict:
    role = getattr(user, "role", None)
    return {
        "id": str(user.uid),
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "phone_number": user.phone_number,
        "default_city": user.default_city,
        "default_commune": user.default_commune,
        "default_address": user.default_address,
        "account_type": user.account_type,
        "role_id": str(role.uid) if role else None,
        "role_code": role.code if role else None,
        "role_name": role.name if role else ("Super Admin" if user.is_superuser else "Client"),
        "permissions": user.effective_permissions,
        "extra_permissions": user.extra_permissions or [],
        "job_title": user.job_title or "",
        "is_2fa_enabled": user.is_2fa_enabled,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "is_active": user.is_active,
        "date_joined": user.date_joined,
    }


async def _get_or_create_client_role() -> StaffRole:
    role, _ = await StaffRole.objects.aget_or_create(
        code="client",
        defaults={
            "name": "Client",
            "description": "Rôle attribué automatiquement à tout client inscrit sur la boutique.",
            "permissions": [],
            "is_system": True,
        },
    )
    return role


# ============================================================================
# 1. AUTHENTIFICATION CLIENT / COLLABORATEUR + GOOGLE + 2FA
# ============================================================================

@router.post("/send-verification-code")
async def send_verification_code(request, data: SendVerificationCodeSchema):
    from datetime import timedelta
    from django.utils import timezone

    email = data.email.strip().lower()
    if await User.objects.filter(email=email).aexists():
        raise HttpError(400, "Un compte avec cette adresse e-mail existe déjà.")

    # Invalider les anciens codes non utilisés pour cette adresse
    await EmailVerificationCode.objects.filter(email=email, used=False).aupdate(used=True)

    code = f"{secrets.randbelow(900000) + 100000}"
    expires_at = timezone.now() + timedelta(minutes=15)
    await EmailVerificationCode.objects.acreate(
        email=email,
        code=code,
        expires_at=expires_at,
    )

    subject, html_body = render_otp_verification_email(code, data.first_name.strip(), minutes=15)
    delivery = await send_brevo_email(
        to=email,
        subject=subject,
        html_body=html_body,
        category="OTP",
        priority="CRITICAL",
    )
    if not delivery.get("delivered"):
        raise HttpError(
            502,
            "Le service d'envoi d'e-mails est momentanément indisponible. Veuillez réessayer un peu plus tard.",
        )

    return {
        "ok": True,
        "message": f"Un code de vérification à 6 chiffres a été envoyé à {email} (valable 15 minutes).",
        "expires_in_minutes": 15,
    }


@router.post("/register")
async def register(request, data: RegisterSchema):
    from django.utils import timezone

    email = data.email.strip().lower()
    exists = await User.objects.filter(email=email).aexists()
    if exists:
        raise HttpError(400, "Un compte avec cette adresse e-mail existe déjà.")

    otp = await EmailVerificationCode.objects.filter(
        email=email,
        used=False,
    ).order_by("-created_at").afirst()

    if not otp:
        raise HttpError(400, "Veuillez d'abord demander un code de vérification par e-mail.")
    if otp.expires_at < timezone.now():
        otp.used = True
        await otp.asave(update_fields=["used"])
        raise HttpError(400, "Ce code de vérification a expiré. Demandez-en un nouveau.")
    if otp.attempts >= 5:
        otp.used = True
        await otp.asave(update_fields=["used"])
        raise HttpError(400, "Trop de tentatives incorrectes. Demandez un nouveau code.")
    if otp.code != data.verification_code.strip():
        otp.attempts += 1
        await otp.asave(update_fields=["attempts"])
        remaining = max(0, 5 - otp.attempts)
        raise HttpError(400, f"Code de vérification invalide ({remaining} essai(s) restant(s)).")

    otp.used = True
    await otp.asave(update_fields=["used"])

    client_role = await _get_or_create_client_role()

    user = await sync_to_async(User.objects.create_user)(
        email=email,
        password=data.password,
        first_name=data.first_name,
        last_name=data.last_name,
        phone_number=data.phone_number,
        default_city=data.default_city,
        default_commune=data.default_commune,
        default_address=data.default_address,
        account_type="CLIENT",
        role=client_role,
        is_staff=False,
    )
    user = await User.objects.select_related("role").aget(id=user.id)

    site_url = resolve_public_site_url(request)
    w_subject, w_html = render_welcome_email(user.first_name, site_url)
    send_or_defer_email(to=user.email, subject=w_subject, html_body=w_html, category="WELCOME")

    remember = bool(getattr(data, "remember_me", False))
    return await _issue_session_response(request, user, remember=remember, status_code=201)


def _req_ip_and_ua(request) -> tuple[str, str]:
    xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
    ip = xff.split(",")[0].strip()[:64] if xff else (request.META.get("REMOTE_ADDR") or "")[:64]
    ua = (request.META.get("HTTP_USER_AGENT") or "")[:255]
    return ip, ua


async def _issue_session_response(request, user, remember: bool = False, status_code: int = 200, family_id: str | None = None):
    """Émet access + refresh rotatif enregistré en BDD et attache les cookies HttpOnly + CSRF."""
    access_ttl = timedelta(days=30) if remember else timedelta(hours=12)
    refresh_ttl = timedelta(days=60) if remember else timedelta(days=14)
    fam = family_id or uuid.uuid4().hex
    refresh_jti = uuid.uuid4().hex
    ip, ua = _req_ip_and_ua(request)

    access_token = create_token(user.id, token_type="access", expires_delta=access_ttl, user=user)
    refresh_token = create_token(
        user.id,
        token_type="refresh",
        expires_delta=refresh_ttl,
        user=user,
        jti=refresh_jti,
        family_id=fam,
    )
    await RefreshTokenRecord.objects.acreate(
        jti=refresh_jti,
        family_id=fam,
        user=user,
        expires_at=timezone.now() + refresh_ttl,
        ip_address=ip,
        user_agent=ua,
    )

    body = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "Bearer",
        "requires_2fa": False,
        "temp_token": "",
        "user": _serialize_user(user),
    }
    resp = JsonResponse(body, status=status_code)
    set_auth_cookies(resp, access_token, refresh_token, remember=remember)
    return resp


async def _handle_post_login_security(request, user) -> None:
    """Réinitialise le verrouillage progressif et alerte par e-mail si connexion admin depuis nouvelle IP."""
    ip, ua = _req_ip_and_ua(request)
    prev_ip = (user.last_login_ip or "").strip()
    is_admin = bool(user.is_staff or user.is_superuser or user.account_type == "COLLABORATOR")

    user.failed_login_attempts = 0
    user.locked_until = None
    user.last_login_ip = ip
    user.last_login_user_agent = ua
    await user.asave(
        update_fields=["failed_login_attempts", "locked_until", "last_login_ip", "last_login_user_agent"]
    )

    if is_admin and prev_ip and ip and ip != prev_ip:
        await record_audit(
            user,
            "ADMIN_NEW_IP_LOGIN",
            f"Connexion administrateur depuis une nouvelle IP ({ip}, précédente : {prev_ip})",
            "User",
            str(user.uid),
        )
        sec_subj, sec_html = render_admin_security_alert_email(
            recipient_name=user.full_name,
            ip=ip,
            prev_ip=prev_ip,
            user_agent=ua,
        )
        fire_and_forget_email(
            to=user.email,
            subject=sec_subj,
            html_body=sec_html,
        )


@router.post("/login")
async def login(request, data: LoginSchema):
    ip, _ = _req_ip_and_ua(request)
    turnstile_tok = request.headers.get("X-Turnstile-Token", "")
    if not verify_turnstile_token(turnstile_tok, ip):
        raise HttpError(400, "Vérification anti-bot Cloudflare Turnstile requise.")

    try:
        user = await User.objects.select_related("role").aget(email=data.email.lower())
    except User.DoesNotExist:
        raise HttpError(401, "Identifiants invalides.")

    if user.locked_until and user.locked_until > timezone.now():
        remaining_min = max(1, int((user.locked_until - timezone.now()).total_seconds() // 60) + 1)
        raise HttpError(
            429,
            f"Compte temporairement verrouillé suite à plusieurs échecs. Réessayez dans {remaining_min} min.",
        )

    valid = await sync_to_async(user.check_password)(data.password)
    if not valid:
        user.failed_login_attempts = int(user.failed_login_attempts or 0) + 1
        if user.failed_login_attempts >= 10:
            user.locked_until = timezone.now() + timedelta(minutes=30)
        elif user.failed_login_attempts >= 8:
            user.locked_until = timezone.now() + timedelta(minutes=15)
        elif user.failed_login_attempts >= 5:
            user.locked_until = timezone.now() + timedelta(minutes=5)
        await user.asave(update_fields=["failed_login_attempts", "locked_until"])
        raise HttpError(401, "Identifiants invalides.")

    if not user.is_active:
        raise HttpError(403, "Ce compte a été désactivé.")

    if user.is_2fa_enabled and user.totp_secret:
        temp_token = create_token(user.id, token_type="2fa_temp", user=user)
        return {
            "access_token": "",
            "refresh_token": "",
            "token_type": "Bearer",
            "requires_2fa": True,
            "temp_token": temp_token,
            "user": _serialize_user(user),
        }

    await _handle_post_login_security(request, user)
    remember = bool(getattr(data, "remember_me", False))
    return await _issue_session_response(request, user, remember=remember, status_code=200)


@router.post("/2fa/verify")
async def verify_2fa_login(request, data: TwoFactorVerifyLoginSchema):
    payload = decode_token(data.temp_token)
    if not payload or payload.get("token_type") != "2fa_temp":
        raise HttpError(401, "Session 2FA expirée. Veuillez vous reconnecter.")

    try:
        user = await User.objects.select_related("role").aget(
            id=payload.get("user_id"), is_active=True
        )
    except User.DoesNotExist:
        raise HttpError(401, "Utilisateur introuvable.")

    now = timezone.now()
    if user.locked_until and user.locked_until > now:
        remaining_min = max(1, int((user.locked_until - now).total_seconds() // 60) + 1)
        raise HttpError(
            429,
            f"Compte temporairement verrouillé suite à plusieurs tentatives. Réessayez dans {remaining_min} min.",
        )

    raw_code = data.code.strip().upper()
    code_hash = hashlib.sha256(raw_code.encode("utf-8")).hexdigest()
    is_valid_totp = verify_totp_code(decrypt_secret(user.totp_secret), raw_code)
    is_valid_backup = False

    if not is_valid_totp and isinstance(user.backup_codes, list):
        if code_hash in user.backup_codes or raw_code in user.backup_codes:
            is_valid_backup = True
            remaining = [c for c in user.backup_codes if c not in (code_hash, raw_code)]
            user.backup_codes = remaining
            await user.asave(update_fields=["backup_codes"])

    if not is_valid_totp and not is_valid_backup:
        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
        update_fields = ["failed_login_attempts"]
        if user.failed_login_attempts >= 5:
            lock_minutes = min(60, 5 * (2 ** min(user.failed_login_attempts - 5, 4)))
            user.locked_until = now + timedelta(minutes=lock_minutes)
            update_fields.append("locked_until")
        await user.asave(update_fields=update_fields)
        raise HttpError(401, "Code 2FA ou code de secours invalide.")

    if user.failed_login_attempts or user.locked_until:
        user.failed_login_attempts = 0
        user.locked_until = None
        await user.asave(update_fields=["failed_login_attempts", "locked_until"])

    await _handle_post_login_security(request, user)
    remember = bool(getattr(data, "remember_me", False))
    return await _issue_session_response(request, user, remember=remember, status_code=200)


def _verify_google_credential(credential: str) -> dict:
    token = (credential or "").strip()
    if not token:
        raise HttpError(401, "Jeton Google manquant.")

    expected_aud = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    if not expected_aud and not settings.DEBUG:
        raise HttpError(503, "Authentification Google non configurée sur le serveur.")
    is_jwt = token.count(".") == 2

    if is_jwt:
        url = f"https://oauth2.googleapis.com/tokeninfo?{urllib.parse.urlencode({'id_token': token})}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            raise HttpError(401, "Jeton Google invalide ou expiré.")

        if expected_aud and payload.get("aud") != expected_aud:
            raise HttpError(401, "Client ID Google non autorisé.")

        email = (payload.get("email") or "").strip().lower()
        if not email or str(payload.get("email_verified", "")).lower() not in ("true", "1"):
            raise HttpError(401, "Adresse e-mail Google non vérifiée.")

        return {
            "email": email,
            "first_name": (payload.get("given_name") or "").strip(),
            "last_name": (payload.get("family_name") or "").strip(),
        }

    # OAuth2 Access Token (fenêtre popup Google Account Chooser)
    if expected_aud:
        info_url = f"https://oauth2.googleapis.com/tokeninfo?{urllib.parse.urlencode({'access_token': token})}"
        info_req = urllib.request.Request(info_url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(info_req, timeout=8) as resp:
                token_info = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
            raise HttpError(401, "Jeton d'accès Google invalide ou expiré.")
        if token_info.get("aud") != expected_aud and token_info.get("azp") != expected_aud:
            raise HttpError(401, "Client ID Google non autorisé.")

    userinfo_req = urllib.request.Request(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(userinfo_req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError):
        raise HttpError(401, "Impossible de récupérer le profil Google.")

    email = (payload.get("email") or "").strip().lower()
    if not email or str(payload.get("email_verified", "")).lower() not in ("true", "1"):
        raise HttpError(401, "Adresse e-mail Google non vérifiée.")

    return {
        "email": email,
        "first_name": (payload.get("given_name") or "").strip(),
        "last_name": (payload.get("family_name") or "").strip(),
    }


@router.post("/google")
async def google_auth(request, data: GoogleAuthSchema):
    profile = await sync_to_async(_verify_google_credential)(data.credential)

    try:
        user = await User.objects.select_related("role").aget(email=profile["email"])
    except User.DoesNotExist:
        client_role = await _get_or_create_client_role()
        user = await sync_to_async(User.objects.create_user)(
            email=profile["email"],
            password=secrets.token_urlsafe(32),
            first_name=profile["first_name"],
            last_name=profile["last_name"],
            phone_number="",
            default_city="Abidjan",
            default_commune="Cocody",
            account_type="CLIENT",
            role=client_role,
            is_staff=False,
        )
        user = await User.objects.select_related("role").aget(id=user.id)

    if not user.is_active:
        raise HttpError(403, "Ce compte a été désactivé.")

    if user.is_2fa_enabled and user.totp_secret:
        temp_token = create_token(user.id, token_type="2fa_temp", user=user)
        return {
            "access_token": "",
            "refresh_token": "",
            "token_type": "Bearer",
            "requires_2fa": True,
            "temp_token": temp_token,
            "user": _serialize_user(user),
        }

    await _handle_post_login_security(request, user)
    remember = bool(getattr(data, "remember_me", False))
    return await _issue_session_response(request, user, remember=remember, status_code=200)


# ============================================================================
# 2. PROFIL UTILISATEUR, MOT DE PASSE & CONFIGURATION 2FA
# ============================================================================

@router.get("/me", response=UserOutSchema, auth=AsyncAuthBearer())
async def get_me(request):
    return _serialize_user(request.auth)


@router.put("/me", response=UserOutSchema, auth=AsyncAuthBearer())
async def update_me(request, data: UpdateProfileSchema):
    user = request.auth
    user.first_name = data.first_name
    user.last_name = data.last_name
    user.phone_number = data.phone_number
    user.default_city = data.default_city
    user.default_commune = data.default_commune
    user.default_address = data.default_address
    if data.job_title is not None and (user.account_type == "COLLABORATOR" or user.is_staff):
        user.job_title = data.job_title
    await user.asave()
    return _serialize_user(user)


@router.post("/change-password", auth=AsyncAuthBearer())
async def change_password(request, data: ChangePasswordSchema):
    user = request.auth
    ok = await sync_to_async(user.check_password)(data.current_password)
    if not ok:
        raise HttpError(400, "Le mot de passe actuel est incorrect.")
    await sync_to_async(user.set_password)(data.new_password)
    await user.asave()
    await RefreshTokenRecord.objects.filter(user_id=user.id, revoked_at__isnull=True).aupdate(
        revoked_at=timezone.now()
    )
    await record_audit(user, "PASSWORD_CHANGED", f"Mot de passe modifié par {user.email}", "User", str(user.id))
    return {"success": True, "message": "Mot de passe mis à jour avec succès."}


@router.post("/2fa/setup", auth=AsyncAuthBearer())
async def setup_2fa(request):
    import base64
    import io
    import segno

    user = request.auth
    if user.is_2fa_enabled:
        raise HttpError(
            400,
            "La 2FA est déjà active. Désactivez-la d'abord avec votre mot de passe ou code actuel avant de la réinitialiser.",
        )
    secret = generate_totp_secret()
    user.totp_secret = encrypt_secret(secret)
    await user.asave(update_fields=["totp_secret"])
    otpauth_uri = build_otpauth_uri(user.email, secret, issuer="ETSLE")

    # Génération 100 % locale du QR Code SVG (aucun envoi vers un serveur tiers)
    buf = io.BytesIO()
    segno.make(otpauth_uri, error="m").save(buf, kind="svg", scale=5, border=2, dark="#0E2920", light="#FFFFFF")
    qr_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    qr_data_uri = f"data:image/svg+xml;base64,{qr_b64}"

    return {
        "secret": secret,
        "otpauth_uri": otpauth_uri,
        "qr_url": qr_data_uri,
    }


@router.post("/2fa/enable", auth=AsyncAuthBearer())
async def enable_2fa(request, data: TwoFactorCodeSchema):
    from django.core.cache import cache

    user = request.auth
    rl_key = f"2fa_enable_attempts:{user.id}"
    attempts = int(cache.get(rl_key) or 0)
    if attempts >= 10:
        raise HttpError(429, "Trop de tentatives 2FA. Veuillez patienter 5 minutes avant de réessayer.")
    if not user.totp_secret:
        raise HttpError(400, "Veuillez d'abord initialiser la configuration 2FA.")
    if not verify_totp_code(decrypt_secret(user.totp_secret), data.code):
        cache.set(rl_key, attempts + 1, timeout=300)
        raise HttpError(400, "Code à 6 chiffres invalide. Vérifiez votre application Authenticator.")
    cache.delete(rl_key)

    codes = generate_backup_codes(6)
    hashed_codes = [hashlib.sha256(c.strip().upper().encode("utf-8")).hexdigest() for c in codes]
    user.is_2fa_enabled = True
    user.backup_codes = hashed_codes
    await user.asave(update_fields=["is_2fa_enabled", "backup_codes"])
    await record_audit(user, "TWO_FA_ENABLED", f"2FA activée pour {user.email}", "User", str(user.id))
    return {
        "enabled": True,
        "backup_codes": codes,
        "user": _serialize_user(user),
    }


@router.post("/2fa/disable", auth=AsyncAuthBearer())
async def disable_2fa(request, data: TwoFactorDisableSchema):
    user = request.auth
    verified = False
    if data.password:
        verified = await sync_to_async(user.check_password)(data.password)
    if not verified and data.code and user.totp_secret:
        verified = verify_totp_code(decrypt_secret(user.totp_secret), data.code)
    if not verified:
        raise HttpError(400, "Mot de passe ou code 2FA requis pour désactiver la 2FA.")

    user.is_2fa_enabled = False
    user.totp_secret = ""
    user.backup_codes = []
    await user.asave(update_fields=["is_2fa_enabled", "totp_secret", "backup_codes"])
    await record_audit(user, "TWO_FA_DISABLED", f"2FA désactivée pour {user.email}", "User", str(user.id))
    return {"enabled": False, "user": _serialize_user(user)}


# ============================================================================
# 3. CARNET D'ADRESSES CLIENT (MAX 3 ADRESSES + GPS RÉEL)
# ============================================================================

@router.get("/addresses", response=List[AddressOutSchema], auth=AsyncAuthBearer())
async def list_my_addresses(request):
    return [a async for a in CustomerAddress.objects.filter(user=request.auth).order_by("-is_default", "-created_at")]


@router.post("/addresses", response={201: AddressOutSchema}, auth=AsyncAuthBearer())
async def create_address(request, data: AddressWriteSchema):
    user = request.auth
    current_count = await CustomerAddress.objects.filter(user=user).acount()
    if current_count >= 3:
        raise HttpError(400, "Vous pouvez enregistrer au maximum 3 adresses de livraison.")

    is_default = data.is_default or current_count == 0
    if is_default:
        await CustomerAddress.objects.filter(user=user, is_default=True).aupdate(is_default=False)

    addr = await CustomerAddress.objects.acreate(
        user=user,
        label=data.label or "Maison",
        recipient_name=data.recipient_name or user.full_name,
        phone=data.phone or user.phone_number,
        delivery_zone_type=data.delivery_zone_type,
        city=data.city,
        commune=data.commune,
        address_details=data.address_details,
        landmark=data.landmark,
        latitude=data.latitude,
        longitude=data.longitude,
        is_default=is_default,
    )
    return 201, addr


@router.put("/addresses/{addr_id}", response=AddressOutSchema, auth=AsyncAuthBearer())
async def update_address(request, addr_id: str, data: AddressWriteSchema):
    user = request.auth
    addr_uid = parse_uuid(addr_id, "Adresse introuvable.")
    try:
        addr = await CustomerAddress.objects.aget(uid=addr_uid, user=user)
    except CustomerAddress.DoesNotExist:
        raise HttpError(404, "Adresse introuvable.")

    if data.is_default:
        await CustomerAddress.objects.filter(user=user, is_default=True).exclude(uid=addr_uid).aupdate(is_default=False)

    addr.label = data.label or addr.label
    addr.recipient_name = data.recipient_name
    addr.phone = data.phone
    addr.delivery_zone_type = data.delivery_zone_type
    addr.city = data.city
    addr.commune = data.commune
    addr.address_details = data.address_details
    addr.landmark = data.landmark
    addr.latitude = data.latitude
    addr.longitude = data.longitude
    addr.is_default = data.is_default
    await addr.asave()
    return addr


@router.delete("/addresses/{addr_id}", auth=AsyncAuthBearer())
async def delete_address(request, addr_id: str):
    user = request.auth
    addr_uid = parse_uuid(addr_id, "Adresse introuvable.")
    deleted, _ = await CustomerAddress.objects.filter(uid=addr_uid, user=user).adelete()
    if not deleted:
        raise HttpError(404, "Adresse introuvable.")
    remaining = await CustomerAddress.objects.filter(user=user).afirst()
    if remaining and not await CustomerAddress.objects.filter(user=user, is_default=True).aexists():
        remaining.is_default = True
        await remaining.asave(update_fields=["is_default"])
    return {"deleted": True}


@router.post("/addresses/{addr_id}/default", response=AddressOutSchema, auth=AsyncAuthBearer())
async def set_default_address(request, addr_id: str):
    user = request.auth
    addr_uid = parse_uuid(addr_id, "Adresse introuvable.")
    try:
        addr = await CustomerAddress.objects.aget(uid=addr_uid, user=user)
    except CustomerAddress.DoesNotExist:
        raise HttpError(404, "Adresse introuvable.")
    await CustomerAddress.objects.filter(user=user, is_default=True).aupdate(is_default=False)
    addr.is_default = True
    await addr.asave(update_fields=["is_default"])
    return addr


# ============================================================================
# 4. ADMINISTRATION : KPIs, RÔLES & PERMISSIONS, COLLABORATEURS, CLIENTS & AUDIT
# ============================================================================

VALID_PERMISSION_SET = set(ALL_PERMISSION_CODES)


def _validate_assignable_permissions(actor, requested: list[str]) -> list[str]:
    """Valide les permissions demandées et empêche toute escalade de privilèges."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in requested or []:
        code = str(raw).strip()
        if not code or code in seen:
            continue
        if code == "*":
            if not actor.is_superuser:
                raise HttpError(403, "Seul un Super Admin peut accorder le joker '*'.")
            cleaned.append("*")
            seen.add("*")
            continue
        if code not in VALID_PERMISSION_SET:
            raise HttpError(400, f"Code de permission inconnu : {code}")
        seen.add(code)
        cleaned.append(code)

    if not actor.is_superuser:
        actor_perms = set(actor.effective_permissions)
        disallowed = [p for p in cleaned if p not in actor_perms]
        if disallowed:
            raise HttpError(
                403,
                "Escalade de privilèges refusée : vous ne pouvez pas accorder des permissions que vous ne détenez pas.",
            )
    return cleaned


def _validate_assignable_role(actor, role: Optional[StaffRole]) -> None:
    """Empêche un non-Super Admin d'assigner super_admin ou un rôle plus privilégié que le sien."""
    if role is None or actor.is_superuser:
        return
    if role.code == "super_admin":
        raise HttpError(403, "Seul un Super Admin peut assigner le rôle Super Admin.")
    role_perms = set(role.permissions or [])
    if "*" in role_perms:
        raise HttpError(403, "Seul un Super Admin peut assigner un rôle avec privilèges complets.")
    actor_perms = set(actor.effective_permissions)
    if not role_perms.issubset(actor_perms):
        raise HttpError(
            403,
            "Escalade de privilèges refusée : ce rôle contient des permissions supérieures aux vôtres.",
        )


@router.get("/v-ctrl-x9k/dashboard", auth=AsyncAdminAuthBearer())
async def admin_dashboard_kpis(request):
    require_permission(request.auth, "dashboard.view")
    def _compute():
        orders_qs = Order.objects.all()
        total_orders = orders_qs.count()
        pending_orders = orders_qs.filter(status="PENDING").count()
        shipping_orders = orders_qs.filter(status="SHIPPING").count()
        delivered_orders = orders_qs.filter(status="DELIVERED").count()
        from store.models import ReturnRequest

        gross_paid_revenue = (
            orders_qs.filter(payment_status="PAID")
            .exclude(status="CANCELLED")
            .aggregate(s=Sum("total_fcfa"))["s"]
            or 0
        )
        refunded_cashout = (
            ReturnRequest.objects.filter(
                cashout_status=ReturnRequest.CashoutStatusChoices.TRANSFERRED
            ).aggregate(s=Sum("refund_amount_fcfa"))["s"]
            or 0
        )
        total_revenue = max(0, int(gross_paid_revenue) - int(refunded_cashout))
        pending_revenue = (
            orders_qs.filter(payment_status="PENDING")
            .exclude(status="CANCELLED")
            .aggregate(s=Sum("total_fcfa"))["s"]
            or 0
        )

        total_products = Product.objects.filter(is_active=True).count()
        total_customers = User.objects.filter(account_type="CLIENT", is_staff=False).count()
        total_collaborators = User.objects.filter(account_type="COLLABORATOR").count()

        low_stock_qs = (
            ProductVariant.objects.select_related("product")
            .filter(product__is_active=True, stock__lte=3)
            .order_by("stock", "product__name")[:12]
        )
        low_stock = [
            {
                "variant_id": str(v.uid),
                "product_id": str(v.product.uid),
                "product_name": v.product.name,
                "size": v.size,
                "color_name": v.color_name,
                "stock": v.stock,
            }
            for v in low_stock_qs
        ]

        recent_orders = [
            {
                "id": str(o.uid),
                "order_number": o.order_number,
                "full_name": o.full_name,
                "city": o.city,
                "commune": o.commune,
                "total_fcfa": o.total_fcfa,
                "status": o.status,
                "payment_method": o.payment_method,
                "created_at": o.created_at.isoformat(),
            }
            for o in orders_qs.order_by("-created_at")[:6]
        ]

        return {
            "total_revenue_fcfa": total_revenue,
            "pending_revenue_fcfa": pending_revenue,
            "refunded_cashout_fcfa": int(refunded_cashout),
            "total_orders": total_orders,
            "pending_orders": pending_orders,
            "shipping_orders": shipping_orders,
            "delivered_orders": delivered_orders,
            "total_products": total_products,
            "total_customers": total_customers,
            "total_collaborators": total_collaborators,
            "low_stock": low_stock,
            "recent_orders": recent_orders,
        }

    return await sync_to_async(_compute)()


@router.get("/v-ctrl-x9k/permissions", auth=AsyncAdminAuthBearer())
async def list_permissions(request):
    if not (
        request.auth.is_superuser
        or request.auth.has_estle_perm("roles.manage")
        or request.auth.has_estle_perm("team.manage")
    ):
        raise HttpError(403, "Permission requise : roles.manage ou team.manage.")
    return ALL_PERMISSIONS


@router.get("/v-ctrl-x9k/roles", response=List[RoleOutSchema], auth=AsyncAdminAuthBearer())
async def list_roles(request):
    if not (
        request.auth.is_superuser
        or request.auth.has_estle_perm("roles.manage")
        or request.auth.has_estle_perm("team.manage")
    ):
        raise HttpError(403, "Permission requise : roles.manage ou team.manage.")
    def _fetch():
        roles = StaffRole.objects.annotate(user_count=Count("users")).order_by("id")
        return [
            {
                "id": str(r.uid),
                "code": r.code,
                "name": r.name,
                "description": r.description,
                "permissions": r.permissions or [],
                "is_system": r.is_system,
                "user_count": r.user_count,
            }
            for r in roles
        ]

    return await sync_to_async(_fetch)()


@router.post("/v-ctrl-x9k/roles", response={201: RoleOutSchema}, auth=AsyncAdminAuthBearer())
async def create_role(request, data: RoleWriteSchema):
    require_permission(request.auth, "roles.manage")
    validated_perms = _validate_assignable_permissions(request.auth, data.permissions)
    code = slugify(data.code or data.name).replace("-", "_")
    if not code:
        raise HttpError(400, "Code de rôle invalide.")
    if await StaffRole.objects.filter(code=code).aexists():
        raise HttpError(400, "Un rôle avec ce code existe déjà.")

    role = await StaffRole.objects.acreate(
        code=code,
        name=data.name.strip(),
        description=data.description.strip(),
        permissions=validated_perms,
        is_system=False,
    )
    await record_audit(request.auth, "ROLE_CREATED", f"Rôle créé : {role.name}", "StaffRole", str(role.uid))
    return 201, {
        "id": str(role.uid),
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "permissions": role.permissions or [],
        "is_system": role.is_system,
        "user_count": 0,
    }


@router.put("/v-ctrl-x9k/roles/{role_id}", response=RoleOutSchema, auth=AsyncAdminAuthBearer())
async def update_role(request, role_id: str, data: RoleWriteSchema):
    require_permission(request.auth, "roles.manage")
    role_uid = parse_uuid(role_id, "Rôle introuvable.")
    try:
        role = await StaffRole.objects.aget(uid=role_uid)
    except StaffRole.DoesNotExist:
        raise HttpError(404, "Rôle introuvable.")

    if role.code == "super_admin" and not request.auth.is_superuser:
        raise HttpError(403, "Seul un Super Admin peut modifier le rôle Super Admin.")

    role.name = data.name.strip()
    role.description = data.description.strip()
    if role.code != "super_admin":
        role.permissions = _validate_assignable_permissions(request.auth, data.permissions)
    await role.asave()
    user_count = await User.objects.filter(role_id=role.id).acount()
    await record_audit(request.auth, "ROLE_UPDATED", f"Rôle mis à jour : {role.name}", "StaffRole", str(role.uid))
    return {
        "id": str(role.uid),
        "code": role.code,
        "name": role.name,
        "description": role.description,
        "permissions": role.permissions or [],
        "is_system": role.is_system,
        "user_count": user_count,
    }


@router.delete("/v-ctrl-x9k/roles/{role_id}", auth=AsyncAdminAuthBearer())
async def delete_role(request, role_id: str):
    require_permission(request.auth, "roles.manage")
    role_uid = parse_uuid(role_id, "Rôle introuvable.")
    try:
        role = await StaffRole.objects.aget(uid=role_uid)
    except StaffRole.DoesNotExist:
        raise HttpError(404, "Rôle introuvable.")
    if role.is_system:
        raise HttpError(400, "Impossible de supprimer un rôle système.")
    name = role.name
    await role.adelete()
    await record_audit(request.auth, "ROLE_DELETED", f"Rôle supprimé : {name}", "StaffRole", str(role_uid))
    return {"deleted": True}


@router.get("/v-ctrl-x9k/collaborators", response=List[UserOutSchema], auth=AsyncAdminAuthBearer())
async def list_collaborators(request):
    require_permission(request.auth, "team.manage")
    users = [
        _serialize_user(u)
        async for u in User.objects.select_related("role")
        .filter(account_type="COLLABORATOR")
        .order_by("-is_superuser", "-date_joined")
    ]
    return users


@router.post("/v-ctrl-x9k/collaborators", response={201: UserOutSchema}, auth=AsyncAdminAuthBearer())
async def create_collaborator(request, data: CollaboratorCreateSchema):
    require_permission(request.auth, "team.manage")
    email = data.email.strip().lower()
    if await User.objects.filter(email=email).aexists():
        raise HttpError(400, "Un utilisateur avec cette adresse e-mail existe déjà.")

    role = None
    if data.role_id:
        role_uid = parse_uuid(data.role_id, "Rôle sélectionné introuvable.")
        try:
            role = await StaffRole.objects.aget(uid=role_uid)
        except StaffRole.DoesNotExist:
            raise HttpError(400, "Rôle sélectionné introuvable.")
        _validate_assignable_role(request.auth, role)

    validated_extra = _validate_assignable_permissions(request.auth, data.extra_permissions)

    user = await sync_to_async(User.objects.create_user)(
        email=email,
        password=data.password,
        first_name=data.first_name.strip(),
        last_name=data.last_name.strip(),
        phone_number=data.phone_number.strip(),
        job_title=data.job_title.strip(),
        account_type="COLLABORATOR",
        role=role,
        extra_permissions=validated_extra,
        is_staff=True,
        is_active=True,
    )
    user = await User.objects.select_related("role").aget(id=user.id)
    await record_audit(
        request.auth,
        "COLLABORATOR_CREATED",
        f"Collaborateur créé : {user.email} ({role.name if role else 'Sans rôle'})",
        "User",
        str(user.uid),
    )
    return 201, _serialize_user(user)


@router.put("/v-ctrl-x9k/collaborators/{collab_id}", response=UserOutSchema, auth=AsyncAdminAuthBearer())
async def update_collaborator(request, collab_id: str, data: CollaboratorUpdateSchema):
    require_permission(request.auth, "team.manage")
    collab_uid = parse_uuid(collab_id, "Collaborateur introuvable.")
    try:
        user = await User.objects.select_related("role").aget(uid=collab_uid, account_type="COLLABORATOR")
    except User.DoesNotExist:
        raise HttpError(404, "Collaborateur introuvable.")
    if user.is_superuser and not request.auth.is_superuser:
        raise HttpError(403, "Seul un Super Admin peut modifier un compte Super Admin.")

    if data.first_name is not None:
        user.first_name = data.first_name.strip()
    if data.last_name is not None:
        user.last_name = data.last_name.strip()
    if data.phone_number is not None:
        user.phone_number = data.phone_number.strip()
    if data.job_title is not None:
        user.job_title = data.job_title.strip()
    if data.role_id is not None:
        if user.id == request.auth.id and not request.auth.is_superuser:
            raise HttpError(403, "Vous ne pouvez pas modifier votre propre rôle.")
        role_uid = parse_uuid(data.role_id, "Rôle introuvable.")
        try:
            target_role = await StaffRole.objects.aget(uid=role_uid)
        except StaffRole.DoesNotExist:
            raise HttpError(400, "Rôle introuvable.")
        _validate_assignable_role(request.auth, target_role)
        user.role = target_role
    if data.extra_permissions is not None:
        if user.id == request.auth.id and not request.auth.is_superuser:
            raise HttpError(403, "Vous ne pouvez pas modifier vos propres permissions directes.")
        user.extra_permissions = _validate_assignable_permissions(
            request.auth, data.extra_permissions
        )
    if data.is_active is not None:
        if user.id == request.auth.id and not data.is_active:
            raise HttpError(400, "Vous ne pouvez pas désactiver votre propre compte.")
        user.is_active = data.is_active
    if data.new_password and len(data.new_password) >= 8:
        await sync_to_async(user.set_password)(data.new_password)

    await user.asave()
    user = await User.objects.select_related("role").aget(id=user.id)
    await record_audit(
        request.auth,
        "COLLABORATOR_UPDATED",
        f"Collaborateur mis à jour : {user.email}",
        "User",
        str(user.uid),
    )
    return _serialize_user(user)


@router.post("/v-ctrl-x9k/collaborators/{collab_id}/reset-2fa", response=UserOutSchema, auth=AsyncAdminAuthBearer())
async def reset_collaborator_2fa(request, collab_id: str):
    require_permission(request.auth, "team.manage")
    collab_uid = parse_uuid(collab_id, "Collaborateur introuvable.")
    try:
        user = await User.objects.select_related("role").aget(uid=collab_uid, account_type="COLLABORATOR")
    except User.DoesNotExist:
        raise HttpError(404, "Collaborateur introuvable.")
    if user.is_superuser and not request.auth.is_superuser:
        raise HttpError(403, "Seul un Super Admin peut réinitialiser la 2FA d'un Super Admin.")
    user.is_2fa_enabled = False
    user.totp_secret = ""
    user.backup_codes = []
    await user.asave(update_fields=["is_2fa_enabled", "totp_secret", "backup_codes"])
    await record_audit(
        request.auth,
        "COLLABORATOR_2FA_RESET",
        f"2FA réinitialisée pour {user.email}",
        "User",
        str(user.uid),
    )
    return _serialize_user(user)


@router.delete("/v-ctrl-x9k/collaborators/{collab_id}", auth=AsyncAdminAuthBearer())
async def delete_collaborator(request, collab_id: str):
    require_permission(request.auth, "team.manage")
    collab_uid = parse_uuid(collab_id, "Collaborateur introuvable.")
    if collab_uid == request.auth.uid:
        raise HttpError(400, "Vous ne pouvez pas supprimer votre propre compte.")
    try:
        user = await User.objects.aget(uid=collab_uid, account_type="COLLABORATOR")
    except User.DoesNotExist:
        raise HttpError(404, "Collaborateur introuvable.")
    if user.is_superuser:
        raise HttpError(400, "Impossible de supprimer le compte Super Admin principal.")
    email = user.email
    await user.adelete()
    await record_audit(request.auth, "COLLABORATOR_DELETED", f"Collaborateur supprimé : {email}", "User", str(collab_uid))
    return {"deleted": True}


@router.get("/v-ctrl-x9k/customers", response=List[CustomerSummarySchema], auth=AsyncAdminAuthBearer())
async def list_customers(request, limit: int = 100, offset: int = 0):
    require_permission(request.auth, "customers.view")
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    def _fetch():
        clients = (
            User.objects.filter(account_type="CLIENT", is_staff=False)
            .prefetch_related("addresses")
            .order_by("-date_joined")[safe_offset : safe_offset + safe_limit]
        )
        order_stats = {
            row["user_id"]: (row["cnt"], row["spent"] or 0)
            for row in Order.objects.filter(user__isnull=False, payment_status="PAID")
            .exclude(status="CANCELLED")
            .values("user_id")
            .annotate(cnt=Count("id"), spent=Sum("total_fcfa"))
        }
        out = []
        for u in clients:
            cnt, spent = order_stats.get(u.id, (0, 0))
            out.append(
                {
                    "id": str(u.uid),
                    "email": u.email,
                    "first_name": u.first_name,
                    "last_name": u.last_name,
                    "phone_number": u.phone_number,
                    "default_city": u.default_city,
                    "default_commune": u.default_commune,
                    "default_address": u.default_address,
                    "is_active": u.is_active,
                    "is_2fa_enabled": u.is_2fa_enabled,
                    "date_joined": u.date_joined,
                    "orders_count": cnt,
                    "total_spent_fcfa": spent,
                    "addresses": list(u.addresses.all()),
                }
            )
        return out

    return await sync_to_async(_fetch)()


@router.post("/v-ctrl-x9k/customers/{customer_id}/toggle-active", auth=AsyncAdminAuthBearer())
async def toggle_customer_active(request, customer_id: str):
    require_permission(request.auth, "customers.manage")
    cust_uid = parse_uuid(customer_id, "Client introuvable.")
    try:
        user = await User.objects.aget(uid=cust_uid, account_type="CLIENT")
    except User.DoesNotExist:
        raise HttpError(404, "Client introuvable.")
    user.is_active = not user.is_active
    await user.asave(update_fields=["is_active"])
    status_label = "réactivé" if user.is_active else "suspendu"
    await record_audit(
        request.auth,
        "CUSTOMER_STATUS_CHANGED",
        f"Compte client {user.email} {status_label}",
        "User",
        str(user.uid),
    )
    return {"id": str(user.uid), "is_active": user.is_active}


# ============================================================================
# 6. NOTIFICATIONS (CLOCHE CLIENT & CLOCHE ADMIN FILTRÉE PAR PERMISSIONS RBAC)
# ============================================================================

def _rewrite_admin_link(link: str) -> str:
    if not link:
        return ""
    if link == "/admin":
        return "/obsidian-atelier-x9k"
    if link.startswith("/admin/"):
        return "/obsidian-atelier-x9k" + link[len("/admin"):]
    return link


@router.get("/notifications", response=NotificationListOutSchema, auth=AsyncAuthBearer())
async def list_client_notifications(request):
    user = request.auth
    qs = Notification.objects.filter(audience="CLIENT", recipient_id=user.id).order_by("-created_at")[:30]
    items = []
    unread = 0
    async for n in qs:
        is_read = bool(n.is_read)
        if not is_read:
            unread += 1
        items.append(
            {
                "id": str(n.uid),
                "audience": n.audience,
                "category": n.category,
                "title": n.title,
                "message": n.message,
                "link": n.link,
                "is_read": is_read,
                "created_at": n.created_at,
            }
        )
    return {"unread_count": unread, "items": items}


@router.post("/notifications/{notif_id}/read", auth=AsyncAuthBearer())
async def mark_client_notification_read(request, notif_id: str):
    user = request.auth
    notif_uid = parse_uuid(notif_id, "Notification introuvable.")
    updated = await Notification.objects.filter(
        uid=notif_uid, audience="CLIENT", recipient_id=user.id
    ).aupdate(is_read=True)
    if not updated:
        raise HttpError(404, "Notification introuvable.")
    return {"ok": True}


@router.post("/notifications/read-all", auth=AsyncAuthBearer())
async def mark_all_client_notifications_read(request):
    user = request.auth
    await Notification.objects.filter(
        audience="CLIENT", recipient_id=user.id, is_read=False
    ).aupdate(is_read=True)
    return {"ok": True}


@router.get("/v-ctrl-x9k/notifications", response=NotificationListOutSchema, auth=AsyncAdminAuthBearer())
async def list_admin_notifications(request):
    user = request.auth
    qs = Notification.objects.filter(audience="ADMIN").filter(
        Q(recipient__isnull=True) | Q(recipient_id=user.id)
    ).order_by("-created_at")[:50]

    items = []
    unread = 0
    async for n in qs:
        if n.required_permission and not user.has_estle_perm(n.required_permission):
            continue
        is_read = n.is_read_for(user.id)
        if not is_read:
            unread += 1
        items.append(
            {
                "id": str(n.uid),
                "audience": n.audience,
                "category": n.category,
                "title": n.title,
                "message": n.message,
                "link": _rewrite_admin_link(n.link),
                "is_read": is_read,
                "created_at": n.created_at,
            }
        )
        if len(items) >= 30:
            break
    return {"unread_count": unread, "items": items}


@router.post("/v-ctrl-x9k/notifications/{notif_id}/read", auth=AsyncAdminAuthBearer())
async def mark_admin_notification_read(request, notif_id: str):
    user = request.auth
    notif_uid = parse_uuid(notif_id, "Notification introuvable.")
    try:
        n = await Notification.objects.aget(uid=notif_uid, audience="ADMIN")
    except Notification.DoesNotExist:
        raise HttpError(404, "Notification introuvable.")
    if n.recipient_id is not None and n.recipient_id != user.id:
        raise HttpError(403, "Accès refusé.")
    if n.required_permission and not user.has_estle_perm(n.required_permission):
        raise HttpError(403, "Permission insuffisante.")

    if n.recipient_id == user.id:
        n.is_read = True
        await n.asave(update_fields=["is_read"])
    else:
        ids = list(n.read_by_ids or [])
        if user.id not in ids:
            ids.append(user.id)
            n.read_by_ids = ids
            await n.asave(update_fields=["read_by_ids"])
    return {"ok": True}


@router.post("/v-ctrl-x9k/notifications/read-all", auth=AsyncAdminAuthBearer())
async def mark_all_admin_notifications_read(request):
    user = request.auth
    qs = Notification.objects.filter(audience="ADMIN").filter(
        Q(recipient__isnull=True) | Q(recipient_id=user.id)
    ).order_by("-created_at")[:50]
    async for n in qs:
        if n.required_permission and not user.has_estle_perm(n.required_permission):
            continue
        if n.recipient_id == user.id:
            if not n.is_read:
                n.is_read = True
                await n.asave(update_fields=["is_read"])
        else:
            ids = list(n.read_by_ids or [])
            if user.id not in ids:
                ids.append(user.id)
                n.read_by_ids = ids
                await n.asave(update_fields=["read_by_ids"])
    return {"ok": True}


def _audit_reference(log) -> str:
    return f"AUD-{log.created_at:%Y%m%d}-{log.uid.hex[:8].upper()}"


def _audit_integrity_hash(log) -> str:
    import hashlib
    import json

    canonical = json.dumps(
        {
            "uid": str(log.uid),
            "created_at": log.created_at.isoformat(),
            "actor_email": log.actor_email,
            "action": log.action,
            "target_type": log.target_type,
            "target_id": log.target_id,
            "summary": log.summary,
            "metadata": log.metadata or {},
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest().upper()


@router.get("/v-ctrl-x9k/audit-logs", response=List[AuditLogOutSchema], auth=AsyncAdminAuthBearer())
async def list_audit_logs(request):
    require_permission(request.auth, "audit.view")
    return [
        {
            "id": str(log.uid),
            "reference": _audit_reference(log),
            "integrity_hash": _audit_integrity_hash(log),
            "actor_email": log.actor_email,
            "action": log.action,
            "target_type": log.target_type,
            "target_id": log.target_id,
            "summary": log.summary,
            "metadata": log.metadata or {},
            "created_at": log.created_at,
        }
        async for log in AuditLog.objects.all().order_by("-created_at")[:300]
    ]


# ============================================================================
# MOT DE PASSE OUBLIÉ & RÉINITIALISATION
# ============================================================================

class ForgotPasswordSchema(Schema):
    email: str


class ResetPasswordSchema(Schema):
    token: str
    new_password: str


@router.post("/forgot-password")
async def forgot_password(request, payload: ForgotPasswordSchema):
    import secrets
    from datetime import timedelta
    from django.utils import timezone
    from .models import PasswordResetToken

    email = payload.email.strip().lower()
    if not email:
        raise HttpError(400, "Veuillez renseigner votre adresse e-mail.")

    user = await User.objects.filter(email=email, is_active=True).afirst()
    if not user:
        return {
            "ok": True,
            "message": "Si un compte existe pour cette adresse, un lien de réinitialisation a été généré.",
        }

    token = secrets.token_urlsafe(32)
    expires_at = timezone.now() + timedelta(hours=1)
    await PasswordResetToken.objects.acreate(
        user=user,
        token=token,
        expires_at=expires_at,
    )
    frontend_url = resolve_public_site_url(request)
    reset_url = f"{frontend_url}/reset-password?token={token}"
    subject, html_body = render_password_reset_email(user.full_name, reset_url)
    await send_brevo_email(
        to=user.email,
        subject=subject,
        html_body=html_body,
        category="PASSWORD_RESET",
        priority="CRITICAL",
    )
    return {
        "ok": True,
        "message": "Un lien sécurisé de réinitialisation a été envoyé à votre adresse e-mail (valable 1 heure).",
    }


@router.post("/reset-password")
async def reset_password(request, payload: ResetPasswordSchema):
    from django.utils import timezone
    from .models import PasswordResetToken

    token = payload.token.strip()
    new_password = payload.new_password
    if not token or len(new_password) < 8:
        raise HttpError(400, "Jeton invalide ou mot de passe trop court (8 caractères minimum).")

    rec = await PasswordResetToken.objects.select_related("user").filter(
        token=token,
        used=False,
        expires_at__gt=timezone.now(),
    ).afirst()
    if not rec:
        raise HttpError(400, "Ce lien de réinitialisation est invalide ou a expiré.")

    user = rec.user
    user.set_password(new_password)
    await user.asave(update_fields=["password"])
    await RefreshTokenRecord.objects.filter(user_id=user.id, revoked_at__isnull=True).aupdate(
        revoked_at=timezone.now()
    )
    rec.used = True
    await rec.asave(update_fields=["used"])
    return {"ok": True, "message": "Votre mot de passe a été mis à jour avec succès."}


# ============================================================================
# 7. ROTATION REFRESH TOKEN + LOGOUT COOKIE + CONFORMITÉ RGPD / ARTCI
# ============================================================================

class RefreshTokenInSchema(Schema):
    refresh_token: Optional[str] = None


class AccountAnonymizeSchema(Schema):
    password: str = ""
    confirm: str = ""


@router.post("/refresh")
async def refresh_session_token(request, data: Optional[RefreshTokenInSchema] = None):
    """
    Rotation stricte des Refresh Tokens + détection de réutilisation (vol de session).
    Si un refresh token déjà consommé est rejoué, toute sa famille est révoquée immédiatement.
    """
    raw_token = (
        (data.refresh_token if data and data.refresh_token else "")
        or request.COOKIES.get(REFRESH_COOKIE_NAME, "")
    ).strip()
    if not raw_token:
        raise HttpError(401, "Refresh token manquant.")

    payload = decode_token(raw_token)
    if not payload or payload.get("token_type") != "refresh":
        raise HttpError(401, "Refresh token invalide ou expiré.")

    jti = payload.get("jti") or ""
    fam = payload.get("fam") or ""
    user_id = payload.get("user_id")

    rec = await RefreshTokenRecord.objects.select_related("user", "user__role").filter(jti=jti).afirst()
    if not rec or rec.user_id != user_id:
        raise HttpError(401, "Session introuvable ou révoquée.")

    now = timezone.now()
    if rec.revoked_at is not None or rec.expires_at <= now:
        raise HttpError(401, "Refresh token révoqué ou expiré.")

    # Détection de vol de session : un token déjà utilisé est rejoué !
    if rec.used_at is not None:
        await RefreshTokenRecord.objects.filter(family_id=rec.family_id, revoked_at__isnull=True).aupdate(
            revoked_at=now
        )
        await record_audit(
            rec.user,
            "REFRESH_TOKEN_REPLAY_DETECTED",
            f"Réutilisation suspecte d'un refresh token (famille {rec.family_id[:8]} révoquée)",
            "User",
            str(rec.user.uid),
        )
        resp = JsonResponse({"detail": "Activité suspecte détectée : session révoquée par sécurité."}, status=401)
        clear_auth_cookies(resp)
        return resp

    if not rec.user.is_active:
        raise HttpError(403, "Compte désactivé.")

    rec.used_at = now
    await rec.asave(update_fields=["used_at"])
    return await _issue_session_response(request, rec.user, remember=False, status_code=200, family_id=fam or rec.family_id)


@router.post("/logout")
async def logout_session(request):
    """Révoque le refresh token actif et supprime tous les cookies HttpOnly + CSRF."""
    raw_token = request.COOKIES.get(REFRESH_COOKIE_NAME, "").strip()
    if raw_token:
        payload = decode_token(raw_token)
        if payload and payload.get("jti"):
            await RefreshTokenRecord.objects.filter(jti=payload["jti"], revoked_at__isnull=True).aupdate(
                revoked_at=timezone.now()
            )
    resp = JsonResponse({"ok": True, "message": "Déconnexion sécurisée effectuée."})
    clear_auth_cookies(resp)
    return resp


@router.get("/me/export", auth=AsyncAuthBearer())
async def export_my_personal_data(request):
    """Conformité RGPD / ARTCI (Droit d'accès & portabilité) : export JSON complet."""
    user = request.auth

    @sync_to_async
    def _gather() -> dict:
        addresses = [
            {
                "label": a.label,
                "recipient_name": a.recipient_name,
                "phone": a.phone,
                "city": a.city,
                "commune": a.commune,
                "address_details": a.address_details,
                "created_at": a.created_at.isoformat(),
            }
            for a in CustomerAddress.objects.filter(user_id=user.id)
        ]
        orders = [
            {
                "order_number": o.order_number,
                "status": o.status,
                "payment_status": o.payment_status,
                "payment_method": o.payment_method,
                "total_fcfa": o.total_fcfa,
                "city": o.city,
                "commune": o.commune,
                "cgv_accepted_at": o.cgv_accepted_at.isoformat() if o.cgv_accepted_at else None,
                "cgv_version": o.cgv_version,
                "created_at": o.created_at.isoformat(),
            }
            for o in Order.objects.filter(Q(user_id=user.id) | Q(email__iexact=user.email)).order_by("-created_at")[:200]
        ]
        reviews = [
            {
                "product": r.product.name if r.product else "",
                "rating": r.rating,
                "title": r.title,
                "comment": r.comment,
                "created_at": r.created_at.isoformat(),
            }
            for r in ProductReview.objects.select_related("product").filter(user_id=user.id)[:200]
        ]
        wishlist = [
            {"product": w.product.name, "slug": w.product.slug, "added_at": w.created_at.isoformat()}
            for w in WishlistItem.objects.select_related("product").filter(user_id=user.id)[:200]
        ]
        return {
            "exported_at": timezone.now().isoformat(),
            "framework": "RGPD / ARTCI (Loi n°2013-450 Côte d'Ivoire)",
            "profile": {
                "uid": str(user.uid),
                "email": user.email,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "phone_number": user.phone_number,
                "default_city": user.default_city,
                "default_commune": user.default_commune,
                "default_address": user.default_address,
                "date_joined": user.date_joined.isoformat(),
            },
            "addresses": addresses,
            "orders": orders,
            "reviews": reviews,
            "wishlist": wishlist,
        }

    payload = await _gather()
    resp = HttpResponse(
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        content_type="application/json; charset=utf-8",
    )
    resp["Content-Disposition"] = 'attachment; filename="etsle-mes-donnees.json"'
    return resp


@router.post("/me/anonymize", auth=AsyncAuthBearer())
async def anonymize_my_account(request, data: AccountAnonymizeSchema):
    """
    Conformité RGPD / ARTCI (Droit à l'effacement) :
    Anonymise toutes les données personnelles tout en préservant les écritures comptables des commandes.
    """
    user = request.auth
    if user.is_superuser:
        raise HttpError(400, "Le compte Super Admin principal ne peut pas être auto-anonymisé.")

    if data.confirm.strip().upper() != "SUPPRIMER":
        raise HttpError(400, "Veuillez saisir le mot 'SUPPRIMER' pour confirmer l'anonymisation définitive.")

    if user.has_usable_password():
        if not data.password or not await sync_to_async(user.check_password)(data.password):
            raise HttpError(400, "Mot de passe actuel incorrect.")

    old_email = user.email
    anon_email = f"deleted-{user.uid.hex[:12]}@anonymized.etsle"

    @sync_to_async
    def _anonymize():
        CustomerAddress.objects.filter(user_id=user.id).delete()
        WishlistItem.objects.filter(user_id=user.id).delete()
        RefreshTokenRecord.objects.filter(user_id=user.id, revoked_at__isnull=True).update(
            revoked_at=timezone.now()
        )
        user.email = anon_email
        user.first_name = "Compte"
        user.last_name = "Anonymisé"
        user.phone_number = ""
        user.default_address = ""
        user.is_2fa_enabled = False
        user.totp_secret = ""
        user.backup_codes = []
        user.is_active = False
        user.set_unusable_password()
        user.save()

    await _anonymize()
    await record_audit(
        None,
        "ACCOUNT_ANONYMIZED_RGPD",
        f"Compte anonymisé à la demande du client ({old_email} -> {anon_email})",
        "User",
        str(user.uid),
    )
    resp = JsonResponse(
        {"ok": True, "message": "Votre compte et vos données personnelles ont été anonymisés avec succès."}
    )
    clear_auth_cookies(resp)
    return resp
