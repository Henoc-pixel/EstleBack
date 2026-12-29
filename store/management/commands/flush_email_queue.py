from django.core.management.base import BaseCommand
from core.mailer import flush_pending_stock_alerts_sync, flush_queued_emails_sync


class Command(BaseCommand):
    help = (
        "Envoie par vague FIFO les e-mails en attente (QueuedEmail) et les alertes retour en stock "
        "éligibles (StockAlert) une fois le quota Brevo réinitialisé. "
        "Ex: python manage.py flush_email_queue --limit=100"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help="Nombre maximum d'e-mails à envoyer dans cette vague (0 = jusqu'à 250).",
        )

    def handle(self, *args, **options):
        limit = int(options.get("limit", 100))
        res = flush_queued_emails_sync(batch_size=limit, respect_backoff=False)
        self.stdout.write(
            self.style.SUCCESS(
                f"File d'attente traitée : {res['sent_count']} envoyé(s), "
                f"{res['remaining_pending']} encore en attente"
                + (f" (arrêt anticipé : {res['last_error']})" if res["stopped_early"] else ".")
            )
        )
        if not res["stopped_early"]:
            s_res = flush_pending_stock_alerts_sync(batch_size=min(limit, 50) if limit > 0 else 50)
            self.stdout.write(
                self.style.SUCCESS(
                    f"Alertes stock traitées : {s_res['sent_count']} envoyée(s), "
                    f"{s_res['remaining_eligible']} éligible(s) restante(s)."
                )
            )
