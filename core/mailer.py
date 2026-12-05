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
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Iterable, Optional

logger = logging.getLogger(__name__)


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


def send_brevo_email_sync(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> dict:
    recipients = [to] if isinstance(to, str) else list(to)
    recipients = [r.strip() for r in recipients if r and r.strip()]
    if not recipients:
        return {"delivered": False, "error": "Aucun destinataire"}

    host = os.getenv("EMAIL_HOST", "smtp-relay.brevo.com").strip()
    port = int(os.getenv("EMAIL_PORT", "587"))
    user = os.getenv("EMAIL_HOST_USER", "").strip()
    password = os.getenv("EMAIL_HOST_PASSWORD", "").strip()
    sender = os.getenv("DEFAULT_FROM_EMAIL", "ETSLE Conciergerie <estlecotedivoire@gmail.com>").strip()

    if not user or not password:
        logger.warning("[ETSLE MAILER] EMAIL_HOST_USER/PASSWORD manquants — envoi ignoré pour %s", recipients)
        return {"delivered": False, "provider": "unconfigured", "error": "SMTP non configuré"}

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(user, password)
            server.sendmail(sender, recipients, msg.as_string())
        return {"delivered": True, "provider": "brevo-smtp"}
    except Exception as exc:
        logger.error("[ETSLE BREVO SMTP ERROR] %s", exc)
        return {"delivered": False, "provider": "brevo-smtp", "error": str(exc)}


async def send_brevo_email(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> dict:
    return await asyncio.to_thread(
        send_brevo_email_sync,
        to=to,
        subject=subject,
        html_body=html_body,
        reply_to=reply_to,
    )


def fire_and_forget_email(
    *,
    to: str | Iterable[str],
    subject: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> None:
    """Envoie un e-mail en tâche de fond sans jamais ralentir la réponse API."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(
            send_brevo_email(to=to, subject=subject, html_body=html_body, reply_to=reply_to)
        )
    except RuntimeError:
        send_brevo_email_sync(to=to, subject=subject, html_body=html_body, reply_to=reply_to)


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


def render_welcome_email(first_name: str, site_url: str) -> tuple[str, str]:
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
        <a href="{_esc(site_url)}/shop" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:13px 26px;text-decoration:none;font-size:11px;letter-spacing:0.22em;text-transform:uppercase;font-weight:700;">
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


def render_order_confirmation_email(order, items: list, site_url: str) -> tuple[str, str]:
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
    track_url = f"{site_url}/order-confirmation/{order.order_number}"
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


def render_newsletter_welcome_email(site_url: str) -> tuple[str, str]:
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
        <a href="{_esc(site_url)}/collections" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:12px 24px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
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
    label = "Échange" if request_type == "EXCHANGE" else "Retour / Remboursement"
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


def render_drop_alert_email(drop_title: str, drop_code: str, site_url: str = "http://localhost:3000") -> tuple[str, str]:
    body = f"""
      <p style="margin:0 0 16px;">Votre inscription prioritaire pour le lancement <strong>{_esc(drop_code)} — {_esc(drop_title)}</strong> est bien confirmée.</p>
      <p style="margin:0 0 16px;">
        Vous recevrez l&apos;accès anticipé avant l&apos;ouverture publique des pièces numérotées ETSLE Abidjan.
      </p>
      <p style="text-align:center;margin:22px 0 4px;">
        <a href="{_esc(site_url)}/drops" style="display:inline-block;background:#0E2920;color:#F2F0EB;border:1px solid #9A8253;padding:12px 24px;text-decoration:none;font-size:11px;letter-spacing:0.2em;text-transform:uppercase;font-weight:700;">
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
