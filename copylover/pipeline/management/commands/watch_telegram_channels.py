import asyncio

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand, CommandError
from telethon.errors import FloodWaitError, RPCError

from bots.models import Channel, Platform
from pipeline.models import TelegramReadCursor
from pipeline.tasks import queue_channel_message
from platforms.base import PlatformError
from platforms.telegram.account import incoming_message, joined_public_channel, login, reader


def _channels():
    return list(Channel.objects.filter(
        source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT, bot__platform=Platform.TELEGRAM,
        bot__is_active=True, outgoing_rules__is_active=True,
        outgoing_rules__destination__source_mode=Channel.SourceMode.BOT,
        outgoing_rules__destination__bot__is_active=True,
    ).distinct())


def _queue(channel, cursor, handle, post_id, message):
    channel.refresh_from_db(fields=["source_mode", "external_id"])
    if (channel.source_mode != Channel.SourceMode.TELEGRAM_ACCOUNT
            or channel.external_id != handle):
        return False
    if message is not None:
        queue_channel_message(channel, message)
    TelegramReadCursor.objects.filter(pk=cursor.pk, last_message_id__lt=post_id).update(last_message_id=post_id)
    return True


async def poll_channel(client, channel):
    handle = channel.external_id
    peer = await joined_public_channel(client, handle)
    cursor = await TelegramReadCursor.objects.filter(channel=channel).afirst()
    if cursor is None:
        recent = await client.get_messages(peer, limit=1)
        await TelegramReadCursor.objects.aget_or_create(
            channel=channel, defaults={"peer_id": peer.id, "last_message_id": recent[0].id if recent else 0})
        return
    if cursor.peer_id != peer.id:
        raise PlatformError("This Telegram username changed channels. Create a new source for the new channel.",
                            code=409)
    async for post in client.iter_messages(peer, min_id=cursor.last_message_id, reverse=True, limit=100):
        if not await sync_to_async(_queue)(channel, cursor, handle, post.id, incoming_message(handle, post)):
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
            channels = await sync_to_async(_channels)()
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
