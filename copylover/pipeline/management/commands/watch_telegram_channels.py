import asyncio

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from telethon.errors import FloodWaitError, RPCError

from bots.models import Channel, Platform
from pipeline.models import TelegramReadCursor
from pipeline.services import watched_channels
from pipeline.tasks import queue_channel_message
from platforms.base import PlatformError
from platforms.telegram.account import incoming_message, joined_public_channel, login, reader


def _queue(channel, cursor, handle, started, post_id, message):
    channel.refresh_from_db(fields=["source_mode", "external_id", "watch_started_at"])
    if (channel.source_mode != Channel.SourceMode.TELEGRAM_ACCOUNT
            or channel.external_id != handle or channel.watch_started_at != started):
        return False
    if message is not None:
        queue_channel_message(channel, message)
    TelegramReadCursor.objects.filter(
        pk=cursor.pk, watch_started_at=started, last_message_id__lt=post_id,
    ).update(last_message_id=post_id)
    return True


async def poll_channel(client, channel):
    await channel.arefresh_from_db(fields=["external_id", "source_mode", "watch_started_at"])
    started = channel.watch_started_at
    if not started or channel.source_mode != Channel.SourceMode.TELEGRAM_ACCOUNT:
        return
    handle = channel.external_id
    peer = await joined_public_channel(client, handle)
    cursor, _ = await TelegramReadCursor.objects.aget_or_create(
        channel=channel, defaults={"peer_id": peer.id, "watch_started_at": started})
    if cursor.peer_id != peer.id:
        raise PlatformError("This Telegram username changed channels. Create a new source for the new channel.",
                            code=409)
    if cursor.watch_started_at != started:
        await TelegramReadCursor.objects.filter(pk=cursor.pk).filter(
            Q(watch_started_at__isnull=True) | Q(watch_started_at__lt=started),
        ).aupdate(watch_started_at=started, last_message_id=0)
        await cursor.arefresh_from_db()
        if cursor.watch_started_at != started:
            return
    offset = {"min_id": cursor.last_message_id} if cursor.last_message_id else {"offset_date": started}
    async for post in client.iter_messages(peer, reverse=True, limit=100, **offset):
        message = None
        if getattr(post, "date", None) and post.date > started:
            message = incoming_message(handle, post)
            if message:
                message.watch_started_at = started.isoformat()
                message.published_at = post.date.isoformat()
        if not await sync_to_async(_queue)(channel, cursor, handle, started, post.id, message):
            break


class Command(BaseCommand):
    help = "Read joined public Telegram channels using a separate Telegram user account."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--login", action="store_true", help="Sign in locally and create the reader session.")
        mode.add_argument("--once", action="store_true", help="Check all configured sources once.")
        parser.add_argument("--interval", type=float, default=30, help="Seconds between checks.")

    def handle(self, *args, **options):
        try:
            if options["login"]:
                asyncio.run(login())
                self.stdout.write("Telegram reader session saved.")
            else:
                if options["interval"] <= 0:
                    raise CommandError("--interval must be positive.")
                asyncio.run(self._watch(options["interval"], options["once"]))
        except PlatformError as error:
            raise CommandError(str(error)) from None
        except (RPCError, OSError) as error:
            raise CommandError(f"Telegram reader unavailable ({type(error).__name__}).") from None
        except KeyboardInterrupt:
            self.stdout.write("Telegram reader stopped.")

    async def _watch(self, interval, once):
        while True:
            channels = await sync_to_async(watched_channels)(Channel.SourceMode.TELEGRAM_ACCOUNT, Platform.TELEGRAM)
            wait = interval
            errors = False
            if channels:
                try:
                    async with reader() as client:
                        for channel in channels:
                            try:
                                await poll_channel(client, channel)
                            except FloodWaitError as error:
                                wait = max(interval, error.seconds)
                                errors = True
                                self.stderr.write(f"Telegram rate limit. Retry in {error.seconds:g} seconds.")
                                break
                            except (PlatformError, ValueError, RPCError) as error:
                                errors = True
                                message = str(error) if isinstance(error, PlatformError) else type(error).__name__
                                self.stderr.write(f"{channel.external_id}: {message}")
                except OSError as error:
                    errors = True
                    self.stderr.write(f"Telegram reader connection failed ({type(error).__name__}).")
            if once:
                if errors:
                    raise CommandError("One or more Telegram sources could not be checked.")
                return
            await asyncio.sleep(wait)
