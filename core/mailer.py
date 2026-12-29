"""Moteur d'envoi d'e-mails ETSLE via Brevo SMTP (TLS 587) + Templates HTML Haute-Couture.

Tous les e-mails transactionnels du backend (Code OTP d'inscription, Bienvenue,
Mot de passe oublié, Confirmation de commande, Suivi de commande, Club Privé Newsletter,
Retours/Échanges RMA, Alertes Stock) passent par ce module de façon asynchrone et non-bloquante.
"""

import asyncio
import html
import logging
import os
import smtplib
import threading
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Iterable, Optional

logger = logging.getLogger(__name__)


def _is_localhost_url(url: str) -> bool:
    low = (url or "").lower()
    return "localhost" in low or "127.0.0.1" in low or "0.0.0.0" in low


def _extract_origin(raw: str) -> str:
    from urllib.parse import urlparse

    val = (raw or "").strip()
    if not val:
        return ""
    try:
        parsed = urlparse(val)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    except Exception:
        return ""
    return ""


def resolve_public_site_url(request=None) -> str:
    """
    Résout automatiquement le vrai domaine public du site pour tous les liens de redirection
    des templates e-mail (en priorité : variable d'environnement de production non-localhost,
    puis origine réelle de la requête HTTP entrante, puis CORS_ALLOWED_ORIGINS, puis localhost en dev).
    """
    for env_key in ("FRONTEND_URL", "NEXT_PUBLIC_SITE_URL", "SITE_URL"):
        candidate = _extract_origin(os.getenv(env_key, ""))
        if candidate and not _is_localhost_url(candidate):
            return candidate

    if request is not None:
        headers = getattr(request, "headers", None) or {}
        for h_name in ("Origin", "origin", "Referer", "referer"):
            origin = _extract_origin(headers.get(h_name, ""))
            if origin and not _is_localhost_url(origin):
                return origin
        fwd_host = (headers.get("X-Forwarded-Host") or headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if fwd_host and not _is_localhost_url(fwd_host):
            fwd_proto = (headers.get("X-Forwarded-Proto") or headers.get("x-forwarded-proto") or "https").split(",")[0].strip()
            candidate = _extract_origin(f"{fwd_proto}://{fwd_host}")
            if candidate:
                return candidate

    cors_raw = os.getenv("CORS_ALLOWED_ORIGINS", "")
    for item in cors_raw.split(","):
        origin = _extract_origin(item)
        if origin and not _is_localhost_url(origin):
            return origin

    if request is not None:
        headers = getattr(request, "headers", None) or {}
        for h_name in ("Origin", "origin", "Referer", "referer"):
            origin = _extract_origin(headers.get(h_name, ""))
            if origin:
                return origin
    for env_key in ("FRONTEND_URL", "NEXT_PUBLIC_SITE_URL", "SITE_URL"):
        candidate = _extract_origin(os.getenv(env_key, ""))
        if candidate:
            return candidate
    return "http://localhost:3000"


def _esc(text: str) -> str:
    return html.escape(str(text or ""))


def format_fcfa(amount: int) -> str:
    return f"{int(amount or 0):,} FCFA".replace(",", " ")


def build_estle_email_html(
    *,
    preheader: str,
    badge: str,
    headline: str,
    body_html: str,
    footer_note: str = "Maison ETSLE • Cocody Riviera, Abidjan, Côte d'Ivoire",
) -> str:
    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{_esc(headline)}</title>
</head>
<body style="margin:0;padding:0;background-color:#F2F0EB;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#080808;">
  <div style="display:none;max-height:0;overflow:hidden;opacity:0;">{_esc(preheader)}</div>
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F2F0EB;padding:32px 14px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px;background-color:#FFFFFF;border:1px solid #D8CEBC;">
          <!-- Header Obsidienne & Or -->
          <tr>
            <td style="background-color:#080808;padding:28px 32px;text-align:center;border-bottom:2px solid #9A8253;">
              <div style="font-size:26px;font-weight:700;letter-spacing:0.32em;color:#F2F0EB;text-transform:uppercase;">ETSLE</div>
              <div style="font-size:10px;letter-spacing:0.28em;color:#C4A76C;text-transform:uppercase;margin-top:6px;">THE ART OF BEING DIFFERENT • ABIDJAN</div>
            </td>
          </tr>
          <!-- Badge + Titre -->
          <tr>
            <td style="padding:32px 32px 12px 32px;">
              <div style="display:inline-block;background-color:#0E2920;color:#C4A76C;border:1px solid #9A8253;padding:5px 12px;font-size:10px;font-weight:700;letter-spacing:0.22em;text-transform:uppercase;margin-bottom:14px;">
                {_esc(badge)}
              </div>
              <h1 style="margin:0;font-size:22px;line-height:1.3;color:#080808;font-weight:700;letter-spacing:0.04em;">
                {_esc(headline)}
              </h1>
            </td>
          </tr>
          <!-- Corps -->
          <tr>
            <td style="padding:12px 32px 32px 32px;font-size:14px;line-height:1.65;color:#2C2B28;">
              {body_html}
            </td>
          </tr>
          <!-- Footer -->
          <tr>
            <td style="background-color:#080808;padding:22px 32px;text-align:center;border-top:1px solid #9A8253;">
              <div style="font-size:11px;color:#C4A76C;letter-spacing:0.16em;text-transform:uppercase;">
                {_esc(footer_note)}
              </div>
              <div style="font-size:10px;color:#A5A29B;margin-top:8px;">
                Cet e-mail a été envoyé automatiquement par la Maison ETSLE. Pour toute assistance : estlecotedivoire@gmail.com
              </div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _notify_admin_smtp_issue_sync(error_msg: str) -> None:
    """Crée au maximum 1 alerte AdminNotification par heure en cas d'échec SMTP Brevo."""
    try:
        from datetime import timedelta
        from django.utils import timezone
        from accounts.models import AdminNotification

        cutoff = timezone.now() - timedelta(hours=1)
        recent = AdminNotification.objects.filter(
            title__startswith="Alerte envoi e-mails",
            created_at__gte=cutoff,
        ).exists()
        if recent:
            return
        AdminNotification.objects.create(
            category="SYSTEM",
            title="Alerte envoi e-mails (file d'attente active)",
            message=(
                f"Un envoi SMTP Brevo a échoué ({error_msg[:180]}). "
                "Les e-mails non livrés sont sauvegardés dans Paramètres → File d'attente E-mails."
            ),
            link="/obsidian-atelier-x9k/settings",
        )
    except Exception:
        pass


def enqueue_email_sync(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
    category: str = "GENERAL",
    last_error: str = "",
) -> bool:
    """Sauvegarde un e-mail dans la table QueuedEmail pour envoi ultérieur (après réinitialisation du quota)."""
    recipients = [to] if isinstance(to, str) else list(to)
    recipients = [r.strip() for r in recipients if r and r.strip()]
    if not recipients:
        return False
    try:
        from store.models import QueuedEmail

        QueuedEmail.objects.create(
            to_emails=", ".join(recipients),
            subject=(subject or "")[:255],
            html_body=html_body or "",
            reply_to=(reply_to or "")[:255],
            category=(category or "GENERAL")[:40].upper(),
            status=QueuedEmail.StatusChoices.PENDING,
            last_error=(last_error or "")[:500],
        )
        if last_error:
            _notify_admin_smtp_issue_sync(last_error)
        return True
    except Exception as exc:
        logger.error("[ETSLE MAIL QUEUE ERROR] %s", exc)
        return False


def should_defer_non_urgent_emails_sync() -> bool:
    """Retourne True si l'admin a activé le mode différé pour les e-mails non urgents."""
    try:
        from store.models import CompanySettings

        cfg = CompanySettings.get_solo()
        return bool(getattr(cfg, "defer_non_urgent_emails", False))
    except Exception:
        return False


def _get_smtp_channel_config(channel: str) -> dict:
    if channel == "SECONDARY":
        host = os.getenv("EMAIL_SECONDARY_HOST", "smtp-relay.brevo.com").strip()
        port = int(os.getenv("EMAIL_SECONDARY_PORT", "587") or "587")
        user = os.getenv("EMAIL_SECONDARY_HOST_USER", "").strip()
        password = os.getenv("EMAIL_SECONDARY_HOST_PASSWORD", "").strip()
        sender = (
            os.getenv("EMAIL_SECONDARY_FROM_EMAIL", "").strip()
            or os.getenv("DEFAULT_FROM_EMAIL", "ETSLE Conciergerie <estlecotedivoire@gmail.com>").strip()
        )
        daily_limit = max(0, int(os.getenv("EMAIL_SECONDARY_DAILY_LIMIT", "300") or "300"))
        return {
            "channel": "SECONDARY",
            "configured": bool(user and password),
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "sender": sender,
            "daily_limit": daily_limit,
        }
    host = os.getenv("EMAIL_HOST", "smtp-relay.brevo.com").strip()
    port = int(os.getenv("EMAIL_PORT", "587") or "587")
    user = os.getenv("EMAIL_HOST_USER", "").strip()
    password = os.getenv("EMAIL_HOST_PASSWORD", "").strip()
    sender = os.getenv("DEFAULT_FROM_EMAIL", "ETSLE Conciergerie <estlecotedivoire@gmail.com>").strip()
    daily_limit = max(0, int(os.getenv("EMAIL_DAILY_LIMIT", "300") or "300"))
    return {
        "channel": "PRIMARY",
        "configured": bool(user and password),
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
        "daily_limit": daily_limit,
    }


def get_daily_email_quota_status_sync() -> dict:
    """
    Retourne l'état du pool multi-comptes Brevo (UTC, aligné sur le reset minuit UTC) :
    - Compte #1 (PRIMARY) : 300/j dédié aux OTP, Mots de passe oubliés, Commandes, Coupons & Cashouts.
    - Compte #2 (SECONDARY) : 300/j dédié aux Alertes stock, Bienvenue, Newsletter, Drops & File différée.
    Capacité combinée : 600 e-mails/jour avec isolation des rôles et failover automatique pour les OTP.
    """
    from django.utils import timezone
    from store.models import DailyEmailUsage

    primary_cfg = _get_smtp_channel_config("PRIMARY")
    secondary_cfg = _get_smtp_channel_config("SECONDARY")
    priority_reserve = max(0, int(os.getenv("EMAIL_PRIORITY_RESERVE", "80") or "80"))
    otp_reserve = min(priority_reserve, max(20, priority_reserve // 2))
    secondary_failover_reserve = 20

    today_utc = timezone.now().date()
    try:
        row = DailyEmailUsage.objects.filter(date=today_utc).first()
        primary_sent = int(row.sent_count) if row else 0
        secondary_sent = int(getattr(row, "secondary_sent_count", 0) or 0) if row else 0
        critical_sent = int(row.critical_sent_count) if row else 0
    except Exception:
        primary_sent = 0
        secondary_sent = 0
        critical_sent = 0

    primary_limit = primary_cfg["daily_limit"]
    secondary_limit = secondary_cfg["daily_limit"] if secondary_cfg["configured"] else 0
    total_limit = primary_limit + secondary_limit if primary_limit > 0 else 0

    return {
        "date": today_utc.isoformat(),
        "sent_today": primary_sent + secondary_sent,
        "primary_sent_today": primary_sent,
        "secondary_sent_today": secondary_sent,
        "critical_sent_today": critical_sent,
        "daily_limit": total_limit,
        "primary_limit": primary_limit,
        "secondary_limit": secondary_limit,
        "secondary_configured": secondary_cfg["configured"],
        "priority_reserve": priority_reserve,
        "otp_reserve": otp_reserve,
        "secondary_failover_reserve": secondary_failover_reserve,
        "normal_cap": max(0, primary_limit - priority_reserve) if primary_limit > 0 else 0,
        "high_cap": max(0, primary_limit - otp_reserve) if primary_limit > 0 else 0,
        "secondary_normal_cap": (
            max(0, secondary_limit - secondary_failover_reserve) if secondary_limit > 0 else 0
        ),
    }


def _increment_daily_email_usage_sync(channel: str = "PRIMARY", is_critical: bool = False) -> None:
    try:
        from django.db.models import F
        from django.utils import timezone
        from store.models import DailyEmailUsage

        today_utc = timezone.now().date()
        is_sec = channel == "SECONDARY"
        obj, created = DailyEmailUsage.objects.get_or_create(
            date=today_utc,
            defaults={
                "sent_count": 0 if is_sec else 1,
                "secondary_sent_count": 1 if is_sec else 0,
                "critical_sent_count": 1 if is_critical else 0,
            },
        )
        if not created:
            updates = {
                "secondary_sent_count" if is_sec else "sent_count": F(
                    "secondary_sent_count" if is_sec else "sent_count"
                )
                + 1
            }
            if is_critical:
                updates["critical_sent_count"] = F("critical_sent_count") + 1
            DailyEmailUsage.objects.filter(pk=obj.pk).update(**updates)
    except Exception:
        pass


def _select_channels_for_priority(priority: str) -> tuple[list[str], str]:
    """
    Sélectionne l'ordre des canaux SMTP Brevo selon la priorité :
    - CRITICAL (OTP, PASSWORD_RESET) : PRIMARY puis failover automatique sur SECONDARY (jamais bloqué).
    - HIGH (Commandes, Coupons, Cashout, Sécurité) : PRIMARY (< high_cap) puis failover sur SECONDARY (< secondary_normal_cap).
    - NORMAL (Alertes stock, Bienvenue, Newsletter, Drops, Équipe) :
        * Si SECONDARY configuré -> EXCLUSIVEMENT SECONDARY (< secondary_normal_cap), ne touche jamais PRIMARY !
        * Sinon -> PRIMARY (< normal_cap) pour préserver la réserve OTP & Commandes.
    """
    prio = (priority or "NORMAL").upper()
    st = get_daily_email_quota_status_sync()
    sec_ok = st["secondary_configured"]
    p_lim = st["primary_limit"]
    s_lim = st["secondary_limit"]
    p_sent = st["primary_sent_today"]
    s_sent = st["secondary_sent_today"]

    if prio == "CRITICAL":
        channels = ["PRIMARY"]
        if sec_ok:
            channels.append("SECONDARY")
        return channels, ""

    if prio == "HIGH":
        channels = []
        if p_lim == 0 or p_sent < st["high_cap"]:
            channels.append("PRIMARY")
        if sec_ok and (s_lim == 0 or s_sent < st["secondary_normal_cap"]):
            channels.append("SECONDARY")
        if not channels:
            return (
                [],
                f"Réserve prioritaire OTP/Mots de passe atteinte ({st['sent_today']}/{st['daily_limit']}).",
            )
        return channels, ""

    # NORMAL (Alertes stock, Marketing, Bienvenue, Newsletter, Drops, Alertes équipe)
    if sec_ok:
        if s_lim == 0 or s_sent < st["secondary_normal_cap"]:
            return ["SECONDARY"], ""
        return (
            [],
            f"Plafond journalier du compte Brevo #2 atteint ({s_sent}/{s_lim}, reprise auto après minuit UTC).",
        )

    if p_lim == 0 or p_sent < st["normal_cap"]:
        return ["PRIMARY"], ""
    return (
        [],
        f"Réserve prioritaire atteinte ({p_sent}/{p_lim}, {st['priority_reserve']} réservés OTP & Commandes).",
    )


def _deliver_via_smtp_channel(
    cfg: dict,
    *,
    recipients: list[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> tuple[bool, str]:
    if not cfg["configured"]:
        return False, "SMTP non configuré"
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = cfg["sender"]
    msg["To"] = ", ".join(recipients)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(cfg["user"], cfg["password"])
            server.sendmail(cfg["sender"], recipients, msg.as_string())
        return True, ""
    except Exception as exc:
        logger.error("[ETSLE BREVO %s SMTP ERROR] %s", cfg["channel"], exc)
        return False, str(exc)


def send_brevo_email_sync(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
    queue_on_failure: bool = False,
    category: str = "GENERAL",
    priority: str = "NORMAL",
) -> dict:
    recipients = [to] if isinstance(to, str) else list(to)
    recipients = [r.strip() for r in recipients if r and r.strip()]
    if not recipients:
        return {"delivered": False, "error": "Aucun destinataire"}

    channels, block_reason = _select_channels_for_priority(priority)
    if not channels:
        queued = False
        if queue_on_failure:
            queued = enqueue_email_sync(
                to=recipients,
                subject=subject,
                html_body=html_body,
                reply_to=reply_to,
                category=category,
                last_error=block_reason,
            )
        return {
            "delivered": False,
            "queued": queued,
            "reserved_for_priority": True,
            "provider": "priority-reserve",
            "error": block_reason,
        }

    last_err = ""
    any_configured = False
    for ch in channels:
        cfg = _get_smtp_channel_config(ch)
        if not cfg["configured"]:
            continue
        any_configured = True
        ok, err = _deliver_via_smtp_channel(
            cfg,
            recipients=recipients,
            subject=subject,
            html_body=html_body,
            reply_to=reply_to,
        )
        if ok:
            _increment_daily_email_usage_sync(
                channel=ch,
                is_critical=(priority or "").upper() == "CRITICAL",
            )
            return {"delivered": True, "provider": f"brevo-smtp-{ch.lower()}", "channel": ch}
        last_err = err

    if not any_configured:
        logger.warning("[ETSLE MAILER] EMAIL_HOST_USER/PASSWORD manquants — envoi ignoré pour %s", recipients)
        return {"delivered": False, "provider": "unconfigured", "error": "SMTP non configuré"}

    queued = False
    if queue_on_failure:
        queued = enqueue_email_sync(
            to=recipients,
            subject=subject,
            html_body=html_body,
            reply_to=reply_to,
            category=category,
            last_error=last_err,
        )
    return {"delivered": False, "queued": queued, "provider": "brevo-smtp", "error": last_err}


async def send_brevo_email(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
    queue_on_failure: bool = False,
    category: str = "GENERAL",
    priority: str = "NORMAL",
) -> dict:
    return await asyncio.to_thread(
        send_brevo_email_sync,
        to=to,
        subject=subject,
        html_body=html_body,
        reply_to=reply_to,
        queue_on_failure=queue_on_failure,
        category=category,
        priority=priority,
    )


def fire_and_forget_email(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
    queue_on_failure: bool = True,
    category: str = "GENERAL",
    priority: str = "HIGH",
) -> None:
    """Envoie un e-mail en tâche de fond sans ralentir l'API ; bascule en file d'attente si Brevo refuse ou si la réserve OTP est atteinte."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(
            send_brevo_email(
                to=to,
                subject=subject,
                html_body=html_body,
                reply_to=reply_to,
                queue_on_failure=queue_on_failure,
                category=category,
                priority=priority,
            )
        )
    except RuntimeError:
        t = threading.Thread(
            target=send_brevo_email_sync,
            kwargs={
                "to": to,
                "subject": subject,
                "html_body": html_body,
                "reply_to": reply_to,
                "queue_on_failure": queue_on_failure,
                "category": category,
                "priority": priority,
            },
            daemon=True,
        )
        t.start()


def send_or_defer_email(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
    category: str = "NON_URGENT",
) -> None:
    """
    Pour les e-mails non urgents (Bienvenue, Newsletter, Drops, Alertes équipe) :
    - Si `defer_non_urgent_emails` est activé en admin → mis directement en file d'attente différée.
    - Sinon → envoyé en priorité NORMAL (s'arrête avant la réserve OTP/Mots de passe et bascule en file d'attente).
    """
    def _worker():
        if should_defer_non_urgent_emails_sync():
            enqueue_email_sync(
                to=to,
                subject=subject,
                html_body=html_body,
                reply_to=reply_to,
                category=category,
                last_error="",
            )
        else:
            send_brevo_email_sync(
                to=to,
                subject=subject,
                html_body=html_body,
                reply_to=reply_to,
                queue_on_failure=True,
                category=category,
                priority="NORMAL",
            )

    threading.Thread(target=_worker, daemon=True).start()


def flush_queued_emails_sync(batch_size: int = 50, respect_backoff: bool = False) -> dict:
    """
    Envoie par vague FIFO les e-mails en attente (`QueuedEmail` status=PENDING).
    - S'arrête immédiatement dès que Brevo refuse un envoi afin de ne rien perdre.
    - En mode automatique (`respect_backoff=True`), attend 30 min après un échec avant de réessayer
      et tolère jusqu'à 48 tentatives (~24h) pour traverser sereinement la réinitialisation minuit UTC de Brevo.
    """
    from datetime import timedelta
    from django.db.models import Q
    from django.utils import timezone
    from store.models import QueuedEmail

    effective_limit = 250 if batch_size <= 0 else min(max(1, int(batch_size)), 250)
    qs = QueuedEmail.objects.filter(status=QueuedEmail.StatusChoices.PENDING)
    if respect_backoff:
        cooldown_cutoff = timezone.now() - timedelta(minutes=60)
        qs = qs.filter(Q(attempts=0) | Q(updated_at__lte=cooldown_cutoff))

    pending = list(qs.order_by("created_at", "id")[:effective_limit])
    sent_count = 0
    stopped_early = False
    last_error = ""

    for item in pending:
        recipients = [e.strip() for e in (item.to_emails or "").split(",") if e.strip()]
        res = send_brevo_email_sync(
            to=recipients,
            subject=item.subject,
            html_body=item.html_body,
            reply_to=item.reply_to or None,
            queue_on_failure=False,
            category=item.category,
        )
        item.attempts = int(item.attempts or 0) + 1
        if res.get("delivered"):
            item.status = QueuedEmail.StatusChoices.SENT
            item.sent_at = timezone.now()
            item.last_error = ""
            item.save(update_fields=["status", "sent_at", "attempts", "last_error", "updated_at"])
            sent_count += 1
        else:
            last_error = str(res.get("error") or "Erreur SMTP")[:500]
            item.last_error = last_error
            if item.attempts >= 48:
                item.status = QueuedEmail.StatusChoices.FAILED
            item.save(update_fields=["status", "attempts", "last_error", "updated_at"])
            stopped_early = True
            break

    remaining_pending = QueuedEmail.objects.filter(
        status=QueuedEmail.StatusChoices.PENDING
    ).count()
    return {
        "sent_count": sent_count,
        "stopped_early": stopped_early,
        "remaining_pending": remaining_pending,
        "last_error": last_error,
    }


def flush_pending_stock_alerts_sync(batch_size: int = 30) -> dict:
    """
    Envoie automatiquement (FIFO) les alertes StockAlert en attente dont le produit/taille est en stock.
    Ne marque `notified=True` qu'après confirmation réelle de livraison Brevo et s'arrête sur refus SMTP.
    """
    from store.models import ProductVariant, StockAlert

    effective_limit = 250 if batch_size <= 0 else min(max(1, int(batch_size)), 250)
    pending_all = list(
        StockAlert.objects.select_related("product")
        .filter(notified=False, product__is_active=True)
        .order_by("created_at", "id")
    )
    if not pending_all:
        return {"sent_count": 0, "stopped_early": False, "remaining_eligible": 0}

    prod_ids = {a.product_id for a in pending_all}
    in_stock_rows = ProductVariant.objects.filter(
        product_id__in=prod_ids, stock__gt=0
    ).values_list("product_id", "size")
    in_stock_by_prod: dict[int, set[str]] = {}
    for pid, sz in in_stock_rows:
        in_stock_by_prod.setdefault(pid, set()).add((sz or "").strip().lower())

    eligible = []
    for a in pending_all:
        avail_sizes = in_stock_by_prod.get(a.product_id, set())
        req_size = (a.size or "").strip().lower()
        if avail_sizes and (not req_size or req_size == "all" or req_size in avail_sizes):
            eligible.append(a)

    to_send = eligible[:effective_limit]
    site_url = resolve_public_site_url()
    sent_count = 0
    stopped_early = False
    for alert in to_send:
        product_url = f"{site_url}/product/{alert.product.slug}"
        size_label = (alert.size or "").strip()
        subject, html_body = render_back_in_stock_email(
            alert.product.name, product_url, size=size_label
        )
        res = send_brevo_email_sync(
            to=alert.email,
            subject=subject,
            html_body=html_body,
            queue_on_failure=False,
            category="STOCK_ALERT",
        )
        if res.get("delivered"):
            StockAlert.objects.filter(id=alert.id).update(notified=True)
            sent_count += 1
        else:
            stopped_early = True
            break

    return {
        "sent_count": sent_count,
        "stopped_early": stopped_early,
        "remaining_eligible": max(0, len(eligible) - sent_count),
    }


_AUTO_WORKER_LOCK = threading.Lock()
_AUTO_WORKER_STARTED = False


def start_email_auto_worker() -> None:
    """
    Démarre un worker d'arrière-plan autonome (zéro intervention humaine) qui vide automatiquement
    `QueuedEmail` et les `StockAlert` éligibles en stock toutes les 15 minutes dès que le quota Brevo le permet.
    Ne démarre pas pendant les commandes CLI (`test`, `migrate`, `check`, `shell`, etc.).
    """
    import sys
    import time

    global _AUTO_WORKER_STARTED
    if os.getenv("DISABLE_EMAIL_AUTO_WORKER", "").strip().lower() in ("1", "true", "yes"):
        return

    skip_cmds = {
        "test",
        "migrate",
        "makemigrations",
        "check",
        "shell",
        "dbshell",
        "collectstatic",
        "flush_email_queue",
        "expire_pending_orders",
    }
    if any(arg in skip_cmds for arg in sys.argv[1:]):
        return

    with _AUTO_WORKER_LOCK:
        if _AUTO_WORKER_STARTED:
            return
        _AUTO_WORKER_STARTED = True

    interval_sec = max(60, int(os.getenv("EMAIL_AUTO_FLUSH_INTERVAL_SECONDS", "3600") or "3600"))
    stock_max_per_cycle = max(1, int(os.getenv("EMAIL_STOCK_ALERT_MAX_PER_CYCLE", "15") or "15"))

    def _loop():
        from django.db import close_old_connections

        # Attendre 45s après le démarrage du serveur pour ne pas ralentir le boot
        time.sleep(45)
        while True:
            try:
                close_old_connections()
                # 1. Priorité aux e-mails en file d'attente (commandes/retours/bienvenue différés)
                q_res = flush_queued_emails_sync(batch_size=20, respect_backoff=True)
                if q_res["sent_count"] > 0:
                    logger.info(
                        "[ETSLE AUTO-MAILER] %s e-mail(s) différé(s) envoyé(s), %s restant(s).",
                        q_res["sent_count"],
                        q_res["remaining_pending"],
                    )
                # 2. Lissage des rappels retour en stock (15 max toutes les 30 min sur compte #2)
                if not q_res["stopped_early"]:
                    s_res = flush_pending_stock_alerts_sync(batch_size=stock_max_per_cycle)
                    if s_res["sent_count"] > 0:
                        logger.info(
                            "[ETSLE AUTO-MAILER] %s alerte(s) stock envoyée(s), %s éligible(s) restante(s).",
                            s_res["sent_count"],
                            s_res["remaining_eligible"],
                        )
            except Exception as exc:
                logger.warning("[ETSLE AUTO-MAILER] Cycle ignoré : %s", exc)
            finally:
                try:
                    close_old_connections()
                except Exception:
                    pass
            time.sleep(interval_sec)

    t = threading.Thread(target=_loop, name="etsle-email-auto-worker", daemon=True)
    t.start()


# ============================================================================
# TEMPLATES MÉTIERS PRÊTS À L'EMPLOI
# ============================================================================

def render_otp_verification_email(code: str, first_name: str = "", minutes: int = 15) -> tuple[str, str]:
    greeting = f"Bonjour <strong>{_esc(first_name)}</strong>," if first_name else "Bonjour,"
    body = f"""
      <p style="margin:0 0 16px;">{greeting}</p>
      <p style="margin:0 0 22px;">
        Pour confirmer l'appartenance de votre adresse e-mail et finaliser votre inscription à la <strong>Maison ETSLE</strong>, saisissez le code de vérification ci-dessous :
      </p>
      <div style="background:#080808;border:1px solid #9A8253;padding:22px;text-align:center;margin:22px 0;">
        <div style="font-size:10px;letter-spacing:0.26em;color:#C4A76C;text-transform:uppercase;margin-bottom:8px;">CODE DE VÉRIFICATION UNIQUE</div>
        <div style="font-family:'Courier New',monospace;font-size:34px;font-weight:700;letter-spacing:0.35em;color:#F2F0EB;">{_esc(code)}</div>
      </div>
      <p style="margin:0 0 12px;font-size:12px;color:#6B6A66;">
        Ce code expire automatiquement dans <strong>{minutes} minutes</strong>. Ne le partagez avec personne.
      </p>
      <p style="margin:0;font-size:12px;color:#6B6A66;">
        Si vous n'êtes pas à l'origine de cette inscription, ignorez simplement cet e-mail.
      </p>
    """
    return (
        f"ETSLE — Votre code de vérification : {code}",
        build_estle_email_html(
            preheader=f"Votre code de vérification ETSLE : {code} (valable {minutes} min)",
            badge="VÉRIFICATION E-MAIL",
            headline="Confirmez votre adresse e-mail",
            body_html=body,
        ),
    )


def render_welcome_email(first_name: str, site_url: str = "") -> tuple[str, str]:
    base_url = (site_url or resolve_public_site_url()).rstrip("/")
    name = first_name or "Membre ETSLE"
    body = f"""
      <p style="margin:0 0 16px;">Bienvenue dans la Maison ETSLE, <strong>{_esc(name)}</strong>.</p>
      <p style="margin:0 0 20px;">
        Votre compte membre est désormais vérifié et actif. Profitez de nos collections architecturales Streetwear &amp; Gothique, de votre liste d'envies synchronisée et du suivi en temps réel de vos livraisons à Abidjan et à l'international.
      </p>
      <div style="background:#F7F5F0;border-left:3px solid #9A8253;padding:14px 18px;margin:20px 0;">
        <div style="font-size:10px;letter-spacing:0.2em;color:#9A8253;font-weight:700;text-transform:uppercase;">PRIVILÈGE BIENVENUE</div>
        <div style="font-size:14px;color:#080808;margin-top:4px;">Utilisez le code <strong>ETSLE10</strong> pour bénéficier de <strong>-10%</strong> sur votre prochaine commande.</div>
      </div>
      <p style="text-align:center;margin:26px 0 6px;">
        <a href="{_esc(base_url)}/shop" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:13px 26px;text-decoration:none;font-size:11px;letter-spacing:0.22em;text-transform:uppercase;font-weight:700;">
          EXPLORER LA BOUTIQUE
        </a>
      </p>
    """
    return (
        "Bienvenue dans la Maison ETSLE — Compte vérifié",
        build_estle_email_html(
            preheader="Votre compte ETSLE est actif — profitez de -10% avec ETSLE10",
            badge="BIENVENUE MEMBRE",
            headline="Votre accès privé ETSLE est ouvert",
            body_html=body,
        ),
    )


def render_password_reset_email(recipient_name: str, reset_url: str) -> tuple[str, str]:
    body = f"""
      <p style="margin:0 0 16px;">Bonjour <strong>{_esc(recipient_name)}</strong>,</p>
      <p style="margin:0 0 22px;">
        Vous avez demandé la réinitialisation du mot de passe de votre compte <strong>ETSLE</strong>. Cliquez sur le bouton ci-dessous pour choisir un nouveau mot de passe (lien sécurisé valable <strong>1 heure</strong>) :
      </p>
      <p style="text-align:center;margin:26px 0;">
        <a href="{_esc(reset_url)}" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:14px 28px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
          RÉINITIALISER MON MOT DE PASSE
        </a>
      </p>
      <p style="margin:18px 0 0;font-size:12px;color:#6B6A66;">
        Si le bouton ne fonctionne pas, copiez ce lien dans votre navigateur :<br/>
        <span style="word-break:break-all;color:#0E2920;">{_esc(reset_url)}</span>
      </p>
    """
    return (
        "ETSLE — Réinitialisation de votre mot de passe",
        build_estle_email_html(
            preheader="Lien sécurisé de réinitialisation de votre mot de passe ETSLE (1h)",
            badge="SÉCURITÉ COMPTE",
            headline="Réinitialisez votre mot de passe",
            body_html=body,
        ),
    )


def render_order_confirmation_email(order, items: list, site_url: str = "") -> tuple[str, str]:
    base_url = (site_url or resolve_public_site_url()).rstrip("/")
    rows = "".join(
        f"""<tr>
          <td style="padding:10px 8px;border-bottom:1px solid #ECE8DF;font-size:13px;">
            <strong>{_esc(it.product_name)}</strong><br/>
            <span style="font-size:11px;color:#6B6A66;">Taille {_esc(it.size)} • {_esc(it.color_name)} × {it.quantity}</span>
          </td>
          <td align="right" style="padding:10px 8px;border-bottom:1px solid #ECE8DF;font-size:13px;font-weight:600;white-space:nowrap;">
            {format_fcfa(it.subtotal_fcfa)}
          </td>
        </tr>"""
        for it in items
    )
    track_url = f"{base_url}/order-confirmation/{order.order_number}"
    body = f"""
      <p style="margin:0 0 16px;">Merci <strong>{_esc(order.full_name)}</strong>,</p>
      <p style="margin:0 0 20px;">
        Votre commande <strong>#{_esc(order.order_number)}</strong> est bien enregistrée par notre atelier d'Abidjan.
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-top:1px solid #9A8253;margin:16px 0;">
        {rows}
        <tr>
          <td style="padding:10px 8px;font-size:12px;color:#6B6A66;">Livraison ({_esc(order.commune)}, {_esc(order.city)})</td>
          <td align="right" style="padding:10px 8px;font-size:12px;color:#6B6A66;">{format_fcfa(order.shipping_fee_fcfa)}</td>
        </tr>
        <tr>
          <td style="padding:12px 8px;border-top:2px solid #080808;font-size:14px;font-weight:700;">TOTAL</td>
          <td align="right" style="padding:12px 8px;border-top:2px solid #080808;font-size:15px;font-weight:700;color:#0E2920;">{format_fcfa(order.total_fcfa)}</td>
        </tr>
      </table>
      <p style="text-align:center;margin:24px 0 6px;">
        <a href="{_esc(track_url)}" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:13px 26px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
          SUIVRE MA COMMANDE &amp; FACTURE
        </a>
      </p>
    """
    return (
        f"ETSLE — Confirmation de commande #{order.order_number}",
        build_estle_email_html(
            preheader=f"Commande #{order.order_number} confirmée ({format_fcfa(order.total_fcfa)})",
            badge=f"COMMANDE #{order.order_number}",
            headline="Votre commande est confirmée",
            body_html=body,
        ),
    )


def render_newsletter_welcome_email(site_url: str = "") -> tuple[str, str]:
    base_url = (site_url or resolve_public_site_url()).rstrip("/")
    body = f"""
      <p style="margin:0 0 16px;">Bienvenue au <strong>Club Privé ETSLE</strong>.</p>
      <p style="margin:0 0 20px;">
        Vous recevrez désormais en avant-première nos prochains drops 540 GSM, invitations aux shows privés d'Abidjan et archives en édition limitée.
      </p>
      <div style="background:#080808;border:1px solid #9A8253;padding:18px;text-align:center;margin:20px 0;">
        <div style="font-size:10px;letter-spacing:0.22em;color:#C4A76C;text-transform:uppercase;">CODE PRIVILÈGE MEMBRE</div>
        <div style="font-family:'Courier New',monospace;font-size:24px;font-weight:700;letter-spacing:0.24em;color:#F2F0EB;margin-top:6px;">ETSLE10</div>
        <div style="font-size:11px;color:#C4A76C;margin-top:4px;">-10% sur votre commande</div>
      </div>
      <p style="text-align:center;margin:22px 0 4px;">
        <a href="{_esc(base_url)}/collections" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:12px 24px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
          DÉCOUVRIR LES COLLECTIONS
        </a>
      </p>
    """
    return (
        "ETSLE — Bienvenue au Club Privé",
        build_estle_email_html(
            preheader="Accès avant-première ETSLE + code -10% ETSLE10",
            badge="CLUB PRIVÉ ETSLE",
            headline="Vous faites partie du Cercle",
            body_html=body,
        ),
    )


def render_rma_email(order_number: str, customer_name: str, request_type: str, status: str, note: str = "") -> tuple[str, str]:
    label = (
        "Échange"
        if request_type == "EXCHANGE"
        else "Retour contre Coupon Avoir"
        if request_type == "COUPON"
        else "Retour / Remboursement"
    )
    body = f"""
      <p style="margin:0 0 16px;">Bonjour <strong>{_esc(customer_name)}</strong>,</p>
      <p style="margin:0 0 16px;">
        Votre demande de <strong>{_esc(label)}</strong> concernant la commande <strong>#{_esc(order_number)}</strong> est actuellement au statut : <strong>{_esc(status)}</strong>.
      </p>
      {f'<div style="background:#F7F5F0;border-left:3px solid #9A8253;padding:12px 16px;margin:16px 0;font-size:13px;">{_esc(note)}</div>' if note else ''}
      <p style="margin:0;font-size:13px;color:#6B6A66;">
        Notre conciergerie d'Abidjan reste à votre disposition pour organiser la prise en charge.
      </p>
    """
    return (
        f"ETSLE — {label} #{order_number} ({status})",
        build_estle_email_html(
            preheader=f"Suivi de votre demande {label} pour la commande #{order_number}",
            badge="CONCIERGERIE RETOURS",
            headline=f"{label} — Commande #{order_number}",
            body_html=body,
        ),
    )


def render_stock_alert_email(product_name: str, size: str = "") -> tuple[str, str]:
    sz_text = f" (Taille {_esc(size)})" if size else ""
    body = f"""
      <p style="margin:0 0 16px;">Votre alerte de disponibilité est enregistrée.</p>
      <p style="margin:0 0 16px;">
        Dès que la pièce <strong>{_esc(product_name)}{sz_text}</strong> sera de nouveau disponible dans notre atelier d'Abidjan, vous serez averti en priorité avant la remise en ligne publique.
      </p>
    """
    return (
        f"ETSLE — Alerte stock activée : {product_name}",
        build_estle_email_html(
            preheader=f"Alerte retour en stock activée pour {product_name}",
            badge="ALERTE RÉASSORT",
            headline="Alerte de disponibilité confirmée",
            body_html=body,
        ),
    )


def render_back_in_stock_email(
    product_name: str,
    product_url: str,
    size: str = "",
) -> tuple[str, str]:
    clean_size = (size or "").strip()
    sz_badge = (
        f"<div style=\"margin:14px 0 20px;padding:10px 14px;background:#FAF8F4;border-left:3px solid #9A8253;font-family:monospace;font-size:12px;color:#0E2920;letter-spacing:0.12em;text-transform:uppercase;\">"
        f"PIÈCE : <strong>{_esc(product_name)}</strong> &nbsp;•&nbsp; TAILLE : <strong>{_esc(clean_size)}</strong>"
        f"</div>"
        if clean_size and clean_size.upper() != "ALL"
        else f"<div style=\"margin:14px 0 20px;padding:10px 14px;background:#FAF8F4;border-left:3px solid #9A8253;font-family:monospace;font-size:12px;color:#0E2920;letter-spacing:0.12em;text-transform:uppercase;\">"
        f"PIÈCE : <strong>{_esc(product_name)}</strong>"
        f"</div>"
    )
    body = f"""
      <p style="margin:0 0 14px;">Bonjour,</p>
      <p style="margin:0 0 14px;">
        Bonne nouvelle : la pièce que vous attendiez est de nouveau disponible à l&apos;Atelier <strong>ETSLE Abidjan</strong>.
      </p>
      {sz_badge}
      <p style="margin:0 0 20px;color:#555550;font-size:13px;">
        Nos réassorts étant produits en quantités limitées, nous vous conseillons de réserver votre pièce rapidement.
      </p>
      <p style="text-align:center;margin:24px 0 8px;">
        <a href="{_esc(product_url)}" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:13px 28px;text-decoration:none;font-size:11px;letter-spacing:0.22em;text-transform:uppercase;font-weight:700;">
          COMMANDER MAINTENANT →
        </a>
      </p>
    """
    return (
        f"ETSLE — De retour en stock : {product_name}",
        build_estle_email_html(
            preheader=f"{product_name} est de nouveau disponible chez ETSLE",
            badge="RETOUR EN STOCK • ACCÈS PRIORITAIRE",
            headline="Votre pièce est de nouveau disponible",
            body_html=body,
        ),
    )


def render_admin_security_alert_email(
    recipient_name: str,
    ip: str,
    prev_ip: str,
    user_agent: str = "",
) -> tuple[str, str]:
    body = f"""
      <p style="margin:0 0 14px;">Bonjour <strong>{_esc(recipient_name or 'Administrateur')}</strong>,</p>
      <p style="margin:0 0 16px;">
        Une connexion à votre espace administrateur <strong>ETSLE</strong> vient d&apos;être détectée depuis une nouvelle adresse IP.
      </p>
      <div style="margin:16px 0 20px;padding:14px 16px;background:#FAF8F4;border:1px solid #E5E2DA;border-left:3px solid #9A8253;font-family:monospace;font-size:12px;color:#111111;line-height:1.7;">
        <div><strong>Nouvelle IP :</strong> {_esc(ip)}</div>
        <div><strong>IP précédente :</strong> {_esc(prev_ip or 'Inconnue')}</div>
        <div><strong>Appareil :</strong> {_esc((user_agent or 'Inconnu')[:160])}</div>
      </div>
      <p style="margin:0;color:#8B1E1E;font-size:13px;font-weight:600;">
        Si vous n&apos;êtes pas à l&apos;origine de cette connexion, changez immédiatement votre mot de passe et révoquez vos sessions actives.
      </p>
    """
    return (
        "[ALERTE SÉCURITÉ ETSLE] Connexion admin depuis un nouvel appareil/IP",
        build_estle_email_html(
            preheader=f"Nouvelle connexion administrateur détectée ({ip})",
            badge="ALERTE SÉCURITÉ • ACCÈS ADMIN",
            headline="Nouvelle connexion administrateur détectée",
            body_html=body,
        ),
    )


def render_drop_alert_email(drop_title: str, drop_code: str, site_url: str = "") -> tuple[str, str]:
    base_url = (site_url or resolve_public_site_url()).rstrip("/")
    body = f"""
      <p style="margin:0 0 16px;">Votre inscription prioritaire pour le lancement <strong>{_esc(drop_code)} — {_esc(drop_title)}</strong> est bien confirmée.</p>
      <p style="margin:0 0 16px;">
        Vous recevrez l&apos;accès anticipé avant l&apos;ouverture publique des pièces numérotées ETSLE Abidjan.
      </p>
      <p style="text-align:center;margin:22px 0 4px;">
        <a href="{_esc(base_url)}/drops" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:12px 24px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
          VOIR LE CALENDRIER DES DROPS
        </a>
      </p>
    """
    return (
        f"ETSLE — Alerte VIP activée : {drop_code}",
        build_estle_email_html(
            preheader=f"Accès VIP prioritaire confirmé pour {drop_title}",
            badge=f"ACCÈS PRIORITAIRE • {drop_code}",
            headline=f"Alerte Drop VIP confirmée : {drop_title}",
            body_html=body,
        ),
    )
