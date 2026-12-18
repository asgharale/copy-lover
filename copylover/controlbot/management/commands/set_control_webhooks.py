from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from controlbot.clients import configured_platforms, control_client
from controlbot.management.commands.run_control_bots import COMMANDS
from platforms.base import PlatformError


class Command(BaseCommand):
    help = "Register (or with --delete, remove) the webhooks of the app's own bots."

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true")

    def handle(self, *args, **opts):
        if not opts["delete"] and not (settings.PUBLIC_BASE_URL and settings.CONTROL_WEBHOOK_SECRET):
            raise CommandError("Set PUBLIC_BASE_URL and CONTROL_WEBHOOK_SECRET first.")
        for p in configured_platforms():
            client = control_client(p)
            try:
                if opts["delete"]:
                    client.delete_webhook()
                else:
                    url = settings.PUBLIC_BASE_URL.rstrip("/") + reverse(
                        "controlbot:webhook", args=[p, settings.CONTROL_WEBHOOK_SECRET])
                    client.set_webhook(url)
                    client.set_commands(COMMANDS)
                self.stdout.write(f"{p}: ok")
            except PlatformError as e:
                self.stdout.write(f"{p}: {e}")
