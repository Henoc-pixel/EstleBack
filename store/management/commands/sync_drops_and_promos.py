"""
Commande Cron de synchronisation automatique ETSLE (toutes les 10 minutes) :
- Passe automatiquement au statut LIVE les DropEvent UPCOMING dont release_date est atteinte
- Désactive proprement les PromoCode (et Coupons Avoir) expirés ou ayant atteint max_uses

Usage (manuel ou Cron VPS/Coolify/Docker) :
    python manage.py sync_drops_and_promos
"""

from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone
from store.models import DropEvent, PromoCode


class Command(BaseCommand):
    help = "Active automatiquement les Drops dont la date est atteinte et désactive les codes promo expirés/épuisés."

    def handle(self, *args, **options):
        now = timezone.now()

        drops_live = DropEvent.objects.filter(
            is_active=True,
            status=DropEvent.StatusChoices.UPCOMING,
            release_date__isnull=False,
            release_date__lte=now,
        ).update(status=DropEvent.StatusChoices.LIVE)

        promos_disabled = PromoCode.objects.filter(is_active=True).filter(
            Q(expires_at__isnull=False, expires_at__lt=now)
            | Q(max_uses__gt=0, uses_count__gte=F("max_uses"))
        ).update(is_active=False)

        self.stdout.write(
            self.style.SUCCESS(
                f"Synchronisation ETSLE terminée : {drops_live} drop(s) passé(s) en LIVE, "
                f"{promos_disabled} code(s) promo/avoir désactivé(s)."
            )
        )
