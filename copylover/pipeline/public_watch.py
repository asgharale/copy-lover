import time

import httpx
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bots.models import Channel
from bots.public_sources import preview_error
from pipeline.models import PublicReadCursor
from pipeline.services import watched_channels
from pipeline.tasks import queue_channel_message
from platforms.base import PlatformError


def poll_preview(client, channel, mode, read_preview):
    channel.refresh_from_db(fields=["source_mode", "external_id", "watch_started_at"])
    started, handle = channel.watch_started_at, channel.external_id
    if not started or channel.source_mode != mode:
        return
    peer_id, posts = read_preview(client, handle, since=started)
    with transaction.atomic():
        channel = Channel.objects.select_for_update().filter(
            pk=channel.pk, source_mode=mode,
            external_id=handle, watch_started_at=started,
        ).first()
        if channel is None:
            return
        cursor, _ = PublicReadCursor.objects.get_or_create(
            channel=channel, defaults={"peer_id": peer_id, "watch_started_at": started, "last_post_at": started})
        if cursor.peer_id != peer_id:
            raise PlatformError("This public username changed channels. Create a new source for the new channel.",
                                code=409)
        if cursor.watch_started_at != started:
            cursor.watch_started_at, cursor.last_post_at, cursor.last_post_ids = started, started, []
        for published, message in posts:
            if published <= started or published < cursor.last_post_at:
                continue
            if published == cursor.last_post_at and message.message_id in cursor.last_post_ids:
                continue
            message.watch_started_at = started.isoformat()
            queue_channel_message(channel, message)
            if published > cursor.last_post_at:
                cursor.last_post_at, cursor.last_post_ids = published, []
            cursor.last_post_ids.append(message.message_id)
        cursor.save(update_fields=["watch_started_at", "last_post_at", "last_post_ids"])


class PublicWatchCommand(BaseCommand):
    source_mode = None
    platform = None
    poll_channel = None

    def get_sources(self):
        return [(self.source_mode, self.platform, self.poll_channel)]

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Check all watched sources once.")
        parser.add_argument("--interval", type=float, default=60, help="Seconds between checks.")

    def handle(self, *args, **options):
        interval = options["interval"]
        if interval <= 0:
            raise CommandError("--interval must be positive.")
        try:
            with httpx.Client(timeout=20, trust_env=False) as client:
                while True:
                    errors = False
                    wait = interval
                    for mode, platform, poll in self.get_sources():
                        for channel in watched_channels(mode, platform):
                            warning = ""
                            try:
                                poll(client, channel)
                            except PlatformError as error:
                                warning = preview_error(mode, error)
                                errors = True
                                self.stderr.write(f"{channel.external_id}: {error}")
                                if error.code == 429 and mode != Channel.SourceMode.RUBIKA_ACCOUNT:
                                    wait = max(wait, error.retry_after or 60)
                                    break
                            finally:
                                if channel.watch_warning != warning:
                                    Channel.objects.filter(pk=channel.pk, watch_started_at=channel.watch_started_at,
                                                           external_id=channel.external_id).update(watch_warning=warning)
                    if options["once"]:
                        if errors:
                            raise CommandError("One or more public previews could not be checked.")
                        return
                    time.sleep(wait)
        except KeyboardInterrupt:
            self.stdout.write("Public preview watcher stopped.")
