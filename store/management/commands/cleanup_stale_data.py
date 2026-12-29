"""
Commande Cron de nettoyage de la base de données ETSLE :
- Purge les notifications déjà lues de plus de 30 jours (et non lues de plus de 90 jours)
- Purge les codes OTP e-mail expirés
- Purge les jetons de réinitialisation mot de passe expirés ou déjà utilisés
- Purge les refresh tokens révoqués ou expirés de plus de 30 jours

Usage (manuel ou Cron quotidien sur VPS/Coolify) :
    python manage.py cleanup_stale_data
"""

from datetime import timedelta
from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone
from accounts.models import (
    EmailVerificationCode,
    Notification,
    PasswordResetToken,
    RefreshTokenRecord,
)
from store.models import StockAlert


class Command(BaseCommand):
    help = "Nettoie les notifications anciennes, codes OTP, tokens de reset, refresh tokens et alertes stock traitées."

    def add_arguments(self, parser):
        parser.add_argument(
            "--notif-days",
            type=int,
            default=30,
            help="Âge en jours des notifications lues à purger (défaut : 30).",
        )

    def handle(self, *args, **options):
        now = timezone.now()
        notif_days = max(7, int(options["notif_days"]))
        read_cutoff = now - timedelta(days=notif_days)
        unread_cutoff = now - timedelta(days=90)
        token_cutoff = now - timedelta(days=30)

        n_deleted, _ = Notification.objects.filter(
            Q(is_read=True, created_at__lt=read_cutoff)
            | Q(created_at__lt=unread_cutoff)
        ).delete()

        otp_deleted, _ = EmailVerificationCode.objects.filter(
            Q(expires_at__lt=now) | Q(used=True, created_at__lt=token_cutoff)
        ).delete()

        reset_deleted, _ = PasswordResetToken.objects.filter(
            Q(expires_at__lt=now) | Q(used=True, created_at__lt=token_cutoff)
        ).delete()

        rt_deleted, _ = RefreshTokenRecord.objects.filter(
            Q(expires_at__lt=token_cutoff) | Q(revoked_at__lt=token_cutoff)
        ).delete()

        alerts_deleted, _ = StockAlert.objects.filter(
            notified=True, created_at__lt=unread_cutoff
        ).delete()

        self.stdout.write(
            self.style.SUCCESS(
                f"Nettoyage ETSLE terminé : {n_deleted} notification(s), "
                f"{otp_deleted} code(s) OTP, {reset_deleted} token(s) reset, "
                f"{rt_deleted} refresh token(s), {alerts_deleted} alerte(s) stock supprimé(s)."
            )
        )
