"""
Commande cron ETSLE : expiration automatique des commandes PENDING non payées (> 30 min).
Restaure atomiquement le stock des ProductVariant et journalise l'annulation.

Usage :
    python manage.py expire_pending_orders --minutes 30
"""

from datetime import timedelta
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from store.models import Order, OrderItem, ProductVariant


class Command(BaseCommand):
    help = "Annule les commandes PENDING non payées expirées et restaure le stock réservé."

    def add_arguments(self, parser):
        parser.add_argument(
            "--minutes",
            type=int,
            default=30,
            help="Délai d'expiration en minutes (par défaut : 30).",
        )

    def handle(self, *args, **options):
        minutes = max(5, int(options["minutes"]))
        cutoff = timezone.now() - timedelta(minutes=minutes)

        expired_ids = list(
            Order.objects.filter(
                status=Order.StatusChoices.PENDING,
                payment_status=Order.PaymentStatusChoices.PENDING,
                created_at__lt=cutoff,
            )
            .exclude(payment_method__in=["COD", "CASH_ON_DELIVERY"])
            .values_list("id", flat=True)
        )

        cancelled_count = 0
        restored_units = 0

        for order_id in expired_ids:
            with transaction.atomic():
                order = (
                    Order.objects.select_for_update()
                    .filter(
                        id=order_id,
                        status=Order.StatusChoices.PENDING,
                        payment_status=Order.PaymentStatusChoices.PENDING,
                    )
                    .first()
                )
                if not order:
                    continue

                for item in OrderItem.objects.filter(order_id=order.id, variant_id__isnull=False):
                    variant = ProductVariant.objects.select_for_update().filter(id=item.variant_id).first()
                    if variant:
                        variant.stock += item.quantity
                        variant.save(update_fields=["stock"])
                        restored_units += item.quantity

                order.status = Order.StatusChoices.CANCELLED
                order.payment_status = Order.PaymentStatusChoices.FAILED
                order.notes = (
                    f"{order.notes}\n[AUTO-EXPIRATION] Commande non payée après {minutes} min — stock libéré."
                ).strip()
                order.save(update_fields=["status", "payment_status", "notes"])
                cancelled_count += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Expiration terminée : {cancelled_count} commande(s) annulée(s), {restored_units} unité(s) restaurée(s)."
            )
        )
