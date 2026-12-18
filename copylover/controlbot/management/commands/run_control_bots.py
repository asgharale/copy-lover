import logging
import time

from django.core.management.base import BaseCommand

from controlbot.clients import configured_platforms, control_client
from controlbot.models import PollOffset
from controlbot.tasks import handle_update
from platforms.base import PlatformError

log = logging.getLogger(__name__)
COMMANDS = [("start", "شروع / منوی اصلی"), ("menu", "منوی اصلی"), ("cancel", "لغو عملیات جاری")]


class Command(BaseCommand):
    help = "Poll the app's own Bale/Telegram bots (dev only; use set_control_webhooks in production)."

    def add_arguments(self, parser):
        parser.add_argument("--interval", type=float, default=1.0)

    def handle(self, *args, **opts):
        platforms = configured_platforms()
        if not platforms:
            self.stdout.write("Set BALE_BOT_TOKEN and/or TELEGRAM_BOT_TOKEN first.")
            return
        clients = {p: control_client(p) for p in platforms}
        offsets = {}
        for p in platforms:
            offsets[p], _ = PollOffset.objects.get_or_create(platform=p)
            try:
                clients[p].delete_webhook()           # webhook and getUpdates exclude each other
                clients[p].set_commands(COMMANDS)
            except PlatformError as e:
                log.warning("%s setup: %s", p, e)
        self.stdout.write(f"Polling {', '.join(platforms)}. Ctrl+C to stop.")
        try:
            while True:
                for p in platforms:
                    off = offsets[p]
                    try:
                        updates = clients[p].get_updates(
                            offset=off.last_update_id + 1 if off.last_update_id else 0, timeout=0)
                    except PlatformError as e:
                        log.warning("%s getUpdates: %s", p, e)
                        continue
                    for upd in updates:
                        try:
                            handle_update.delay(p, upd)
                        except Exception:
                            log.exception("%s: update %s failed", p, upd.get("update_id"))
                            break
                        off.last_update_id = max(off.last_update_id, upd["update_id"])
                    if updates:
                        off.save(update_fields=["last_update_id"])
                time.sleep(opts["interval"])
        except KeyboardInterrupt:
            self.stdout.write("Stopped.")
