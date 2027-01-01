import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from django.conf import settings
from django.core.cache import cache

from platforms.base import IncomingMessage, MediaType, PlatformError


LOGIN_REQUIRED = "ابتدا مدیر سرور باید وارد حساب خوانندهٔ روبیکا شود."
LIMIT = 50 * 1024 * 1024
COOLDOWN = "rubika:cooldown"
WAIT_MESSAGE = "روبیکا موقتاً درخواست‌ها را محدود کرده است. چند دقیقه دیگر دوباره تلاش می‌کنیم."


def session_path():
    path = Path(settings.RUBIKA_READER_SESSION_FILE)
    if (not path.is_absolute() or path.suffix != ".rp" or path.is_symlink()
            or path.resolve().is_relative_to(settings.BASE_DIR.parent)):
        raise PlatformError(LOGIN_REQUIRED, code=401)
    return path


def _no_prompt(*args):
    raise PlatformError(LOGIN_REQUIRED, code=401)


@asynccontextmanager
async def reader(login=False):
    path = session_path()
    if not login and (not path.is_file() or (os.name == "posix" and path.stat().st_mode & 0o077)):
        raise PlatformError(LOGIN_REQUIRED, code=401)
    if login and path.exists():
        raise PlatformError("نشست روبیکا از قبل موجود است. دسترسی کانال را بررسی کنید.", code=409)
    try:
        import aiohttp
        from rubpy import Client, exceptions
    except ImportError:
        raise PlatformError("بستهٔ requirements-rubika.txt روی سرور نصب نشده است.", code=500) from None

    class ReaderClient(Client):
        async def get_me(self):
            # An unsigned getUserInfo returns INVALID_INPUT instead of RubPy's
            # expected NOT_REGISTERED. Only enter its login flow for a new session.
            if not self.auth:
                if login:
                    raise exceptions.NotRegistered("New session")
                raise PlatformError(LOGIN_REQUIRED, code=401)
            return await super().get_me()

    # RubPy logs session details at INFO. Do not propagate those to application logs.
    logger = logging.Logger("rubika-reader", level=logging.CRITICAL + 1)
    if login:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        db = Path(tmp) / "login.rp" if login else path
        client = ReaderClient(str(db), logger=logger, timeout=8, max_retries=1)
        client.name = "Copylover"
        try:
            await client.connect()
            # Replace the library's unverified connector before the first request.
            conn = client.connection
            await conn.session.close()
            conn.session = aiohttp.ClientSession(headers=conn.headers, timeout=aiohttp.ClientTimeout(total=8))
            phone = getpass("Rubika phone (+98...): ").strip() if login else None
            if login and not re.fullmatch(r"(?:\+98|98|0)9[0-9]{9}", phone):
                raise PlatformError("شماره را با پیش‌شمارهٔ ایران وارد کنید.", code=400)
            with patch("rubpy.methods.utilities.start.input", getpass if login else _no_prompt, create=True):
                await client.start(phone_number=phone)
            if not client.session.information():
                raise PlatformError(LOGIN_REQUIRED, code=401)
            yield client
        finally:
            await client.disconnect()
            client.session._connection.close()
        if login:
            db.chmod(0o600)
            os.link(db, path)


async def login():
    async with reader(login=True):
        pass


def restricted(data):
    return any(data.get(key) for key in (
        "is_private", "is_restricted", "is_protected", "is_content_protected", "is_forward_disabled",
        "is_save_content_disabled", "no_forward", "is_deleted", "is_banned", "is_forwarding_disabled"
    )) or data.get("can_forward") is False


async def resolve(client, handle, guid=None):
    handle = handle.removeprefix("@").lower()
    if not re.fullmatch("[a-z0-9_]{1,99}", handle):
        raise PlatformError("نام کاربری عمومی روبیکا را وارد کنید.", code=400)
    channel = {}
    if not guid:
        result = (await client.get_object_by_username(handle)).original_update
        channel = result.get("channel") or {}
        guid = channel.get("channel_guid")
    if (not guid or not guid.startswith("c") or restricted(channel)
            or (channel.get("username") or handle).lower().lstrip("@") != handle):
        raise PlatformError("کانال عمومی روبیکا پیدا نشد یا بازنشر آن مجاز نیست.", code=403)
    info = (await client.get_channel_info(guid)).original_update
    details = info.get("channel") or {}
    chat = info.get("chat") or {}
    if (details.get("channel_guid") != guid or restricted(details) or restricted(chat)
            or (details.get("username") or channel.get("username") or "").lower().lstrip("@") != handle):
        raise PlatformError("شناسه یا مجوز انتشار کانال روبیکا قابل تأیید نیست.", code=403)
    return guid, chat.get("last_message_id") or (chat.get("last_message") or {}).get("message_id")


def attachment(post):
    sticker = post.get("sticker") or {}
    return post.get("file_inline") or sticker.get("file") or sticker.get("file_inline") or {}


def incoming(handle, guid, post, since):
    mid = str(post.get("message_id", ""))
    if (not mid.isdecimal() or not post.get("time") or restricted(post)
            or post.get("object_guid", guid) != guid or post.get("is_edited")):
        return
    published = datetime.fromtimestamp(int(post["time"]), UTC)
    if since and published <= since:
        return
    file = attachment(post)
    content = post.get("text") or ""
    kind, filename = MediaType.NONE, None
    if file:
        ext = str(file.get("mime", "")).lower().split("/")[-1]
        kind, filename = {
            "Image": (MediaType.PHOTO, "photo.jpg"),
            "Video": (MediaType.VIDEO, "video.mp4"),
            "Gif": (MediaType.VIDEO, "animation.mp4") if ext == "mp4" else (MediaType.ANIMATION, "animation.gif"),
            "Sticker": (MediaType.PHOTO, "sticker.webp"),
        }.get("Sticker" if post.get("sticker") else file.get("type"), (MediaType.DOCUMENT, "file.bin"))
    elif not content or post.get("type", "Text") != "Text":
        return
    msg = IncomingMessage("rubika", guid, "channel", mid, chat_username=handle, text=content,
                          source_mode="rubika_account", published_at=published.isoformat(),
                          media_type=kind, media_file_id=mid if file else None, media_file_name=filename)
    return published, msg


async def history(username, since, guid=None):
    async with reader() as client:
        guid, latest = await resolve(client, username, guid)
        response = await client.get_messages(guid, str(int(latest) + 1) if latest else "0", 50)
        rows = response.original_update.get("messages")
        if not rows and latest:
            rows = (await client.get_messages_interval(guid, latest)).original_update.get("messages")
        if not rows:
            raise PlatformError("پیامی در روبیکا قابل خواندن نیست. عضویت حساب خواننده را بررسی کنید.", code=403)
        posts = [item for p in rows if (item := incoming(username.lstrip("@"), guid, p, since))]
        return guid, sorted(posts, key=lambda item: (item[0], int(item[1].message_id)))


def run(operation, timeout):
    async def bounded():
        return await asyncio.wait_for(operation, timeout)
    try:
        return asyncio.run(bounded())
    except PlatformError:
        raise
    except Exception as exc:
        if type(exc).__name__ == "TooRequests":
            cache.set(COOLDOWN, True, 300)
            raise PlatformError(WAIT_MESSAGE, code=429, retry_after=300) from None
        raise PlatformError(f"ارتباط با روبیکا ناموفق بود ({type(exc).__name__}).", code=502) from None


def read_preview(client, username, since=None):
    from pipeline.models import PublicReadCursor

    if cache.get(COOLDOWN):
        raise PlatformError(WAIT_MESSAGE, code=429, retry_after=300)
    # Avoid rate-limited username lookups. resolve still checks the current
    # public username and sharing permissions on every read.
    guid = PublicReadCursor.objects.filter(
        channel__external_id__iexact=username, channel__source_mode="rubika_account",
        peer_id__startswith="c",
    ).values_list("peer_id", flat=True).first()
    return run(history(username, since, guid), 18)


async def _download(handle, guid, mid, kind, output):
    async with reader() as client:
        if (await resolve(client, handle, guid))[0] != guid:
            raise PlatformError("کانال روبیکا تغییر کرده است.", code=403)
        response = await client.get_messages_by_id(guid, [str(mid)])
        post = next((p for p in response.original_update.get("messages", [])
                     if str(p.get("message_id")) == str(mid)), None)
        item = incoming(handle, guid, post, None) if post else None
        if not item or item[1].media_type != kind:
            raise PlatformError("فایل روبیکا دیگر در دسترس نیست.", code=403)
        file = attachment(post)
        size, dc = int(file["size"]), int(file["dc_id"])
        if not 0 < size <= LIMIT or dc <= 0:
            raise PlatformError("حجم فایل نامعتبر یا بیش از ۵۰ مگابایت است.", code=413)
        url = f"https://messenger{dc}.iranlms.ir/GetFile.ashx"
        headers = {"auth": client.auth, "access-hash-rec": str(file["access_hash_rec"]),
                   "file-id": str(file["file_id"]), "user-agent": client.user_agent}
        async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
            for start in range(0, size, 512 * 1024):
                end = min(start + 512 * 1024, size)
                headers.update({"start-index": str(start), "last-index": str(end - 1)})
                async with http.stream("POST", url, headers=headers) as resp:
                    resp.raise_for_status()
                    async for chunk in resp.aiter_bytes(65536):
                        if output.tell() + len(chunk) > end:
                            raise PlatformError("حجم فایل روبیکا معتبر نیست.", code=502)
                        output.write(chunk)
                if output.tell() != end:
                    raise PlatformError("دانلود فایل روبیکا کامل نشد.", code=502)
        output.seek(0)
        return output


def download_media(handle, guid, mid, kind, output):
    if cache.get(COOLDOWN):
        raise PlatformError(WAIT_MESSAGE, code=429, retry_after=300)
    return run(_download(handle, guid, mid, kind, output), 100)
