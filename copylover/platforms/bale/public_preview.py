import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from platforms.base import IncomingMessage, MediaType, PlatformError

_CHUNK = re.compile(r"<script\b[^>]*>\s*self\.__next_f\.push\((.*?)\)</script>", re.S)
_HEADER = re.compile(rb"([0-9a-f]*):")
_HANDLE = re.compile(r"[a-z0-9_]+")
_MEDIA_HOST = re.compile(r"file-(?:gw|cdn)\d*\.ble\.ir")
_MEDIA = {kind.name: kind for kind in (MediaType.PHOTO, MediaType.VIDEO, MediaType.DOCUMENT,
                                      MediaType.AUDIO, MediaType.VOICE, MediaType.ANIMATION)}


def _records(html):
    chunks = []
    for match in _CHUNK.finditer(html):
        args = json.loads(match[1])
        if len(args) == 2 and args[0] == 1 and isinstance(args[1], str):
            chunks.append(args[1])

    data = "".join(chunks).encode("utf-8")
    offset = 0
    records, strings = [], {}
    while header := _HEADER.match(data, offset):
        offset = header.end()
        if data[offset:offset + 1] == b"T":
            # React Flight stores long text as a UTF-8 byte count followed by raw text.
            comma = data.index(b",", offset)
            end = comma + 1 + int(data[offset + 1:comma], 16)
            strings["$" + header[1].decode()] = data[comma + 1:end].decode("utf-8")
            offset = end
        else:
            end = data.find(b"\n", offset)
            if end < 0:
                end = len(data)
            row = data[offset:end]
            if row.startswith((b"{", b"[")):
                records.append(json.loads(row))
            offset = end + 1
    return records, strings


def _locate_channel(records, handle):
    pending = list(records)
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            group = node.get("group")
            if (isinstance(group, dict) and str(group.get("nick", "")).lower() == handle
                    and group.get("isChannel") is True and group.get("isPrivate") is False
                    and isinstance(node.get("messages"), list)):
                return str(group["peer"]["id"]), node["messages"]
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    raise PlatformError("Bale did not return a readable public channel preview.", code=404)


def _text(value, strings):
    if isinstance(value, dict):
        value = value.get("text")
    if not isinstance(value, str):
        return ""
    if value.startswith("$$"):
        return value[1:]
    if re.fullmatch(r"\$[0-9a-f]+", value):
        return strings.get(value, "")
    return value


def _media_url(value):
    if not isinstance(value, str):
        return None
    url = urlsplit(value)
    if (url.scheme == "https" and url.netloc == url.hostname and _MEDIA_HOST.fullmatch(url.hostname or "")
            and url.path.startswith("/proxy_download/")):
        return value
    return None


def parse_preview(html, handle, since=None):
    """Return the public peer ID and the posts included in its current preview."""
    try:
        records, strings = _records(html)
        peer_id, raw_posts = _locate_channel(records, handle)
        posts = []
        for raw in raw_posts:
            if raw.get("hasProtectedContent") or raw.get("noForwards"):
                continue
            published = datetime.fromtimestamp(int(raw["date"]) / 1000, UTC)
            if since is not None and published <= since:
                continue
            kind = raw.get("type")
            body = raw.get("message") or {}
            media_type, file_id, filename = MediaType.NONE, None, None
            if kind == "TEXT":
                text = _text(body.get("textMessage"), strings)
            elif kind in _MEDIA:
                document = body.get("documentMessage") or {}
                text = _text(document.get("caption"), strings)
                file_id = _media_url(document.get("url"))
                if file_id is None:
                    continue
                media_type, filename = _MEDIA[kind], document.get("name")
            else:
                continue
            if not text.strip() and file_id is None:
                continue
            message = IncomingMessage(
                platform="bale", chat_id=peer_id, chat_type="channel", message_id=str(raw["rid"]),
                chat_username=handle, text=text, media_type=media_type, media_file_id=file_id,
                media_file_name=filename, source_mode="bale_public", published_at=published.isoformat(),
            )
            posts.append((published, message))
        return peer_id, sorted(posts, key=lambda item: (item[0], item[1].message_id))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError) as error:
        raise PlatformError("Bale changed the format of its public channel preview.", code=502) from error


def _fetch(client, url, max_bytes, content_prefix):
    try:
        with client.stream("GET", url, follow_redirects=False) as response:
            response.raise_for_status()
            if not response.headers.get("content-type", "").lower().startswith(content_prefix):
                raise PlatformError("Unexpected content from the Bale public preview.", code=502)
            data = bytearray()
            for block in response.iter_bytes():
                data.extend(block)
                if len(data) > max_bytes:
                    raise PlatformError("Bale public content exceeds the download limit.", code=413)
            return bytes(data)
    except httpx.HTTPStatusError as error:
        retry = error.response.headers.get("retry-after", "")
        raise PlatformError("The Bale public preview request failed.", code=error.response.status_code,
                            retry_after=int(retry) if retry.isdecimal() else None) from None
    except httpx.HTTPError:
        raise PlatformError("Could not reach the Bale public preview.") from None


def read_preview(client, username, since=None):
    handle = username.lstrip("@").lower()
    if not _HANDLE.fullmatch(handle) or handle == "peer":
        raise PlatformError("Enter a public Bale channel username.", code=400)
    html = _fetch(client, f"https://ble.ir/s/{handle}", 4 * 1024 * 1024, ("text/html",))
    return parse_preview(html.decode("utf-8", errors="replace"), handle, since)


def download_media(url):
    if not _media_url(url):
        raise PlatformError("The media is not hosted on Bale’s public file service.", code=400)
    with httpx.Client(timeout=30, trust_env=False) as client:
        return _fetch(client, url, 50 * 1024 * 1024,
                      ("image/", "video/", "audio/", "application/"))
