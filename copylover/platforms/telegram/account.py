from contextlib import asynccontextmanager
import os
from urllib.parse import unquote, urlsplit

from django.conf import settings
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError
from telethon.sessions import StringSession
from telethon.tl.types import MessageMediaWebPage

from platforms.base import IncomingMessage, MediaType, PlatformError


def _client(session):
    api_id = settings.TELEGRAM_READER_API_ID
    api_hash = settings.TELEGRAM_READER_API_HASH
    if not api_id.isdecimal() or not api_hash:
        raise PlatformError("Set TELEGRAM_READER_API_ID and TELEGRAM_READER_API_HASH.", code=400)
    proxy = None
    if settings.TELEGRAM_PROXY:
        try:
            url = urlsplit(settings.TELEGRAM_PROXY)
            kind = {"socks4": "socks4", "socks5": "socks5", "socks5h": "socks5", "http": "http"}[url.scheme]
            if not url.hostname or not url.port:
                raise ValueError
            proxy = (kind, url.hostname, url.port, True,
                     unquote(url.username) if url.username else None,
                     unquote(url.password) if url.password else None)
        except (KeyError, ValueError):
            raise PlatformError("TELEGRAM_PROXY must have a supported scheme, host, and port.", code=400) from None
    return TelegramClient(StringSession(session), int(api_id), api_hash,
                          receive_updates=False, flood_sleep_threshold=0, proxy=proxy)


async def login():
    path = settings.TELEGRAM_READER_SESSION_FILE
    if path.exists():
        raise PlatformError("The Telegram reader session file already exists.", code=400)
    client = _client("")
    try:
        await client.start()
        if (await client.get_me()).bot:
            raise PlatformError("The Telegram reader needs a user account.", code=400)
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as file:
            file.write(client.session.save())
    finally:
        await client.disconnect()


@asynccontextmanager
async def reader():
    try:
        session = settings.TELEGRAM_READER_SESSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        raise PlatformError("The Telegram reader session is unavailable. Use --login first.", code=400) from None
    if not session:
        raise PlatformError("The Telegram reader session file is empty.", code=400)
    try:
        client = _client(session)
    except ValueError:
        raise PlatformError("The Telegram reader session is invalid.", code=400) from None
    try:
        await client.connect()
        me = await client.get_me()
        if me is None or me.bot:
            raise PlatformError("The Telegram reader needs an authorized user account.", code=401)
        yield client
    finally:
        await client.disconnect()


async def joined_public_channel(client, handle):
    entity = await client.get_entity(handle)
    usernames = {getattr(entity, "username", None)}
    usernames.update(item.username for item in (getattr(entity, "usernames", None) or []) if item.active)
    if (not getattr(entity, "broadcast", False) or getattr(entity, "left", True)
            or handle.lstrip("@").lower() not in {name.lower() for name in usernames if name}):
        raise PlatformError("The reader account must join this public Telegram channel first.", code=403)
    if getattr(entity, "noforwards", False):
        raise PlatformError("This Telegram channel has restricted forwarding.", code=403)
    return entity


def incoming_message(handle, post):
    media = getattr(post, "media", None)
    if (getattr(post, "action", None) or getattr(post, "noforwards", False)
            or getattr(post, "ttl_period", None) or getattr(media, "ttl_seconds", None)):
        return None
    text = getattr(post, "message", "") or ""
    media_type, file_id, filename = MediaType.NONE, None, None
    if media and not isinstance(media, MessageMediaWebPage):
        if getattr(post, "sticker", None) or getattr(post, "video_note", None):
            return None
        for field in ("photo", "gif", "voice", "video", "audio", "document"):
            if getattr(post, field, None):
                media_type = MediaType.ANIMATION if field == "gif" else MediaType(field)
                file_id, filename = str(post.id), getattr(post.file, "name", None)
                break
        else:
            return None
    if not text.strip() and media_type == MediaType.NONE:
        return None
    return IncomingMessage(
        platform="telegram", chat_id=str(post.peer_id.channel_id), chat_type="channel",
        message_id=str(post.id), chat_username=handle.lstrip("@"), text=text,
        media_type=media_type, media_file_id=file_id, media_file_name=filename,
        media_group_id=str(post.grouped_id) if getattr(post, "grouped_id", None) else None,
        source_mode="telegram_account",
    )


async def download_media(handle, peer_id, message_id, output=None):
    try:
        async with reader() as client:
            entity = await joined_public_channel(client, handle)
            if str(entity.id) != str(peer_id):
                raise PlatformError("The Telegram username no longer matches the source channel.", code=409)
            post = await client.get_messages(entity, ids=int(message_id))
            incoming = incoming_message(handle, post) if post else None
            if incoming is None or not incoming.media_file_id:
                raise PlatformError("The Telegram source media is unavailable for copying.", code=404)
            data = await client.download_media(post, file=bytes if output is None else output)
            if not data or (output is not None and not output.tell()):
                raise PlatformError("Telegram did not return the source media.", code=404)
            return data
    except FloodWaitError as error:
        raise PlatformError("Telegram account file download is rate-limited.",
                            code=429, retry_after=error.seconds) from None
    except RPCError as error:
        raise PlatformError("Telegram account file download failed.",
                            code=error.code) from None
