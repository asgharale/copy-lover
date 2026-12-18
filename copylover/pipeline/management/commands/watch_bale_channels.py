import time

import httpx
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bots.models import Channel, Platform
from pipeline.models import BaleReadCursor
from pipeline.services import watched_channels
from pipeline.tasks import queue_channel_message
from platforms.bale.public_preview import read_preview
from platforms.base import PlatformError


def poll_channel(client, channel):
    channel.refresh_from_db(fields=["source_mode", "external_id", "watch_started_at"])
    started, handle = channel.watch_started_at, channel.external_id
    if not started or channel.source_mode != Channel.SourceMode.BALE_PUBLIC:
        return
    peer_id, posts = read_preview(client, handle, since=started)
    with transaction.atomic():
        channel = Channel.objects.select_for_update().filter(
            pk=channel.pk, source_mode=Channel.SourceMode.BALE_PUBLIC,
            external_id=handle, watch_started_at=started,
        ).first()
        if channel is None:
            return
        cursor, _ = BaleReadCursor.objects.get_or_create(
            channel=channel, defaults={"peer_id": peer_id, "watch_started_at": started, "last_post_at": started})
        if cursor.peer_id != peer_id:
            raise PlatformError("This Bale username changed channels. Create a new source for the new channel.",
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


class Command(BaseCommand):
    help = "Check public Bale previews for opted-in channels without signing in to Bale."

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
                    for channel in watched_channels(Channel.SourceMode.BALE_PUBLIC, Platform.BALE):
                        try:
                            poll_channel(client, channel)
                        except PlatformError as error:
                            errors = True
                            self.stderr.write(f"{channel.external_id}: {error}")
                            if error.code == 429:
                                wait = max(interval, error.retry_after or 60)
                                break
                    if options["once"]:
                        if errors:
                            raise CommandError("One or more Bale previews could not be checked.")
                        return
                    time.sleep(wait)
        except KeyboardInterrupt:
            self.stdout.write("Bale preview watcher stopped.")
