from django.apps import AppConfig


class StoreConfig(AppConfig):
    name = "store"

    def ready(self):
        from core.mailer import start_email_auto_worker

        start_email_auto_worker()
