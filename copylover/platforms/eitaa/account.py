"""Read-only media recovery for public Eitaa sources."""
import asyncio
import os
import re
from getpass import getpass
from pathlib import Path

from django.conf import settings

from platforms.base import MediaType, PlatformError

LIMIT = 50 * 1024 * 1024


class RefreshTokenMixin:
    async def invoke(self, method, params=None, *, kind="client", token=None):
        result = await super().invoke(method, params, kind=kind, token=token)
        if token is not None or not isinstance(result, dict) or result.get("_") != "eitaa_updates_expire_token":
            return result
        # Another worker may already have renewed the shared reader session.
        current = await self.store.aget(self.profile.name)
        if current.token == self.profile.token:
            s = self.settings
            info = s.web_profile.app_info(build_version=s.build_version, app_version=s.app_version)
            refreshed = await super().invoke("eitaaRefreshToken", {"app_info": info})
            if not isinstance(refreshed, dict) or not refreshed.get("token"):
                raise PlatformError("تمدید نشست خوانندهٔ ایتا ناموفق بود. ورود حساب را بررسی کنید.", code=401)
            current.token = refreshed["token"]
            await self.save_profile(current)
        self.profile = current
        result = await super().invoke(method, params, kind=kind)
        if isinstance(result, dict) and result.get("_") == "eitaa_updates_expire_token":
            raise PlatformError("نشست خوانندهٔ ایتا منقضی شده است.", code=401)
        return result


def enabled(source):
    if not settings.EITAA_READER_SESSION_FILE or source.source_mode != "eitaa_public":
        return False
    if not re.fullmatch(r"@[a-zA-Z0-9_]{1,99}", source.external_id):
        return False
    sources = settings.EITAA_READER_SOURCES
    return "*" in sources or f"{source.pk}:{source.external_id.lower()}" in sources


async def _client(login=False):
    try:
        from eitaa_cli import EitaaClient
        from eitaa_cli.config import EitaaSettings
    except ImportError:
        raise PlatformError("Install requirements-eitaa.txt first.", code=400) from None
    path = Path(settings.EITAA_READER_SESSION_FILE)
    if not path.is_absolute() or path.resolve().is_relative_to(settings.BASE_DIR.parent) or path.is_symlink():
        raise PlatformError("Set an absolute EITAA_READER_SESSION_FILE outside the project.", code=400)
    if login:
        if path.exists():
            raise PlatformError("Reader session already exists.", code=400)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    elif not path.is_file() or (os.name == "posix" and path.stat().st_mode & 0o077):
        raise PlatformError("Missing or insecure Eitaa session. Use --login and file mode 600.", code=400)
    class ReaderClient(RefreshTokenMixin, EitaaClient):
        pass

    return await ReaderClient.create(EitaaSettings(session_file=path, timeout=10, endpoint=None),
                                     require_auth=not login)


async def login():
    async with await _client(login=True) as client:
        phone = getpass("Eitaa phone (+98...): ").strip()
        challenge = await client.auth.request_code(phone)
        result = await client.auth.sign_in(phone, challenge.phone_code_hash, getpass("Eitaa code: ").strip())
        if result.get("_") != "auth.authorization" or not client.profile.token:
            raise PlatformError("Existing Eitaa account sign-in failed.", code=401)


def _file_type(doc):
    mime = doc.get("mime_type")
    sticker = any(a.get("_") == "documentAttributeSticker" for a in doc.get("attributes", []))
    if sticker and mime in ("image/webp", "image/png"):
        return MediaType.PHOTO, "sticker." + mime.split("/")[1]
    if sticker and mime in ("application/x-tgsticker", "video/webm"):
        return MediaType.DOCUMENT, "sticker.webm" if mime == "video/webm" else "sticker.tgs"
    if mime == "video/mp4":
        return MediaType.VIDEO, "video.mp4"
    raise PlatformError("Unsupported Eitaa attachment.", code=415)


async def _public_peer(client, handle):
    resolved = await client.search.resolve_username(handle)
    channel_id = resolved.get("peer", {}).get("channel_id")
    chat = next((c for c in resolved.get("chats", []) if c.get("id") == channel_id), None)
    # Eitaa can serve a public post even when the reader isn't a subscriber (left=True).
    if (not channel_id or not chat or not chat.get("broadcast") or not chat.get("access_hash")
            or (chat.get("username") or "").lower() != handle):
        raise PlatformError("Could not verify the public Eitaa channel and username.", code=403)
    if chat.get("kicked") or chat.get("noforwards") or chat.get("restricted") or chat.get("restriction_reason"):
        raise PlatformError("Eitaa channel access or sharing is restricted.", code=403)
    return {"_": "inputPeerChannel", "channel_id": channel_id, "access_hash": chat["access_hash"]}


async def album_ids(source, message_id, items):
    """Map missing preview videos to verified members of the same Eitaa group."""
    if not enabled(source) or not 2 <= len(items) <= 10:
        raise PlatformError("آلبوم ایتا برای این مبدأ قابل دریافت نیست.", code=403)
    try:
        async with asyncio.timeout(30), await _client() as client:
            peer = await _public_peer(client, source.external_id[1:].lower())
            anchor = int(message_id)
            history = await client.messages.history(peer, offset_id=anchor + 11, limit=22)
            rows = history.get("messages", [])
            group = next((m.get("grouped_id") for m in rows if m.get("id") == anchor), None)
            members = sorted((m for m in rows if group and m.get("grouped_id") == group),
                             key=lambda m: m["id"])
            if len(members) != len(items):
                raise PlatformError("همهٔ اعضای آلبوم ایتا قابل تأیید نیستند.", code=502)
            ids = {}
            for index, (post, item) in enumerate(zip(members, items), 1):
                if post.get("peer_id", {}).get("channel_id") != peer["channel_id"]:
                    raise PlatformError("کانال آلبوم ایتا تغییر کرده است.", code=403)
                if item["media_type"] == MediaType.VIDEO and not item.get("file_id"):
                    if (post.get("media") or {}).get("document", {}).get("mime_type") != "video/mp4":
                        raise PlatformError("ترتیب ویدئوهای آلبوم ایتا قابل تأیید نیست.", code=403)
                    ids[index] = post["id"]
            return ids
    except PlatformError:
        raise
    except Exception as exc:
        raise PlatformError(f"Eitaa album lookup failed ({type(exc).__name__}).", code=502) from None


async def _download(client, handle, post_id, output):
    peer = await _public_peer(client, handle)
    channel_id = peer["channel_id"]
    post = await client.messages.get_by_id(peer, post_id)
    if (not post or post.get("id") != post_id or post.get("peer_id", {}).get("channel_id") != channel_id
            or post.get("noforwards") or post.get("restriction_reason") or post.get("ttl_period")):
        raise PlatformError("Eitaa post missing or restricted.", code=403)
    media = post.get("media") or {}
    if media.get("ttl_seconds"):
        raise PlatformError("Temporary media cannot be copied.", code=403)
    doc = media.get("document") or {}
    kind, name = _file_type(doc)
    size = doc.get("size", 0)
    if not 0 < size <= LIMIT:
        raise PlatformError("Eitaa file empty or over 50 MiB.", code=413)
    location = {"_": "inputDocumentFileLocation", "id": doc["id"], "access_hash": doc["access_hash"],
                "file_reference": doc.get("file_reference", b""), "thumb_size": ""}
    while output.tell() < size:
        limit = min(512 * 1024, size - output.tell())
        response = await client.invoke_object("upload.getFile", {
            "location": location, "offset": output.tell(), "limit": limit, "cdn_supported": False,
        }, kind="download")
        chunk = response.get("bytes")
        if response.get("_") != "upload.file" or not chunk or len(chunk) > limit:
            raise PlatformError("Incomplete Eitaa file.", code=502)
        output.write(chunk)
    output.seek(0)
    header = output.read(12)
    if name == "video.mp4" and header[4:8] != b"ftyp":
        raise PlatformError("Expected an MP4 video.", code=415)
    if name == "sticker.webp" and (header[:4] != b"RIFF" or header[8:] != b"WEBP"):
        raise PlatformError("Expected a WebP sticker.", code=415)
    if name == "sticker.png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
        raise PlatformError("Expected a PNG sticker.", code=415)
    output.seek(0)
    return kind, name


async def download(source, message_id, output):
    if not enabled(source):
        raise PlatformError("Eitaa source not enabled for this reader.", code=403)
    try:
        async with asyncio.timeout(90), await _client() as client:
            return await _download(client, source.external_id[1:].lower(), int(message_id), output)
    except PlatformError:
        raise
    except Exception as exc:
        # Never pass client exceptions containing session information into message logs.
        raise PlatformError(f"Eitaa reader failed ({type(exc).__name__}).", code=502) from None
