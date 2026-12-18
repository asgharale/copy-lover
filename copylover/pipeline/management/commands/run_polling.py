import logging
import time

from django.core.management.base import BaseCommand

from bots.models import Bot
from pipeline.tasks import process_update
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Poll getUpdates for all active bots (dev only; use webhooks in production)."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=2.0)
        parser.add_argument("--process-backlog", action="store_true",
                            help="also process updates the platform stored while we were offline")

    def handle(self, *args, **opts):
        bots = [b for b in Bot.objects.filter(is_active=True)
                if get_client_class(b.platform).can_receive]
        if not bots:
            self.stdout.write("No active bots that can receive messages.")
            return
        clients = {b.pk: get_client(b.platform, b.token) for b in bots}
        for bot in bots:
            self._prepare(bot, clients[bot.pk], opts["process_backlog"])

        self.stdout.write(f"Polling {len(bots)} bot(s). Ctrl+C to stop.")
        try:
            while True:
                for bot in bots:
                    self._poll(bot, clients[bot.pk])
                time.sleep(opts["interval"])
        except KeyboardInterrupt:
            self.stdout.write("Stopped.")

    def _prepare(self, bot, client, process_backlog):
        try:
            client.delete_webhook()          # webhook and getUpdates are mutually exclusive
        except PlatformError as e:
            logger.warning("%s: deleteWebhook failed: %s", bot, e)
        if bot.last_update_id == 0 and not process_backlog:
            try:                              # jump to the newest update, skip the old backlog
                latest = client.get_updates(offset=-1, timeout=0)
                if latest:
                    bot.last_update_id = latest[-1]["update_id"]
                    bot.save(update_fields=["last_update_id", "updated_at"])
            except PlatformError as e:
                logger.warning("%s: could not skip backlog: %s", bot, e)

    def _poll(self, bot, client):
        offset = bot.last_update_id + 1 if bot.last_update_id else 0
        try:
            updates = client.get_updates(offset=offset, timeout=0)
        except PlatformError as e:
            logger.warning("%s: getUpdates failed: %s", bot, e)
            return
        for upd in updates:
            try:
                process_update.delay(bot.pk, upd)
            except Exception:
                logger.exception("%s: failed processing update %s", bot, upd.get("update_id"))
            bot.last_update_id = max(bot.last_update_id, upd["update_id"])
        if updates:
            bot.save(update_fields=["last_update_id", "updated_at"])