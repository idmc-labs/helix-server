from django.apps import AppConfig


class HawkConfig(AppConfig):
    name = "apps.hawk"

    def ready(self):
        super().ready()

        from apps.hawk import receivers

        receivers.connect()
