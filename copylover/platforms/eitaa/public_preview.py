import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from platforms.base import IncomingMessage, MediaType, PlatformError
from platforms.public_http import fetch_public

BASE = "https://eitaa.com/"
_BACKGROUND = re.compile(r"""background-image:\s*url\(\s*['"]?([^'"\s)]+)""", re.I)
_MEDIA_PATH = re.compile(r"/download_[a-f0-9]+")


def _media_url(value):
    if not value:
        return None
    try:
        url = urlsplit(urljoin(BASE, value))
    except ValueError:
        return None
    if url.scheme == "https" and url.netloc == "eitaa.com" and _MEDIA_PATH.fullmatch(url.path):
        return url.geturl()
    return None


def _attachments(post):
    items = []
    for photo in post.select(".etme_widget_message_photo_wrap"):
        background = _BACKGROUND.search(photo.get("style", ""))
        url = _media_url(background[1]) if background else None
        if url:
            items.append({"media_type": MediaType.PHOTO, "file_id": url, "file_name": "photo.jpg"})
    for video in post.select("video"):
        source = video.select_one("source[src]")
        url = _media_url(video.get("src") or (source.get("src") if source else None))
        if url:
            items.append({"media_type": MediaType.VIDEO, "file_id": url, "file_name": "video.mp4"})
    return items


def parse_preview(html, handle, since=None):
    soup = BeautifulSoup(html, "html.parser")
    history = soup.select_one(".etme_channel_history")
    if history is None:
        raise PlatformError("Eitaa did not return a readable public channel preview.", code=404)
    posts = []
    for post in history.select(".etme_widget_message[data-post]"):
        username, _, post_id = post["data-post"].partition("/")
        if username.lower() != handle or not re.fullmatch(r"[0-9]{1,20}", post_id):
            continue
        if (post.get("data-protected") in ("1", "true") or "noforwards" in post.get("class", [])
                or post.select_one(".message_protected")):
            continue
        stamp = post.select_one(".etme_widget_message_date time[datetime]")
        try:
            published = datetime.fromisoformat(stamp["datetime"]) if stamp else None
        except ValueError:
            continue
        if not published or not published.tzinfo or (since is not None and published <= since):
            continue

        message_text = post.select_one(".etme_widget_message_text")
        if message_text:
            for br in message_text.select("br"):
                br.replace_with("\n")
        text = message_text.get_text().strip() if message_text else ""
        items = _attachments(post)
        if not items and post.select_one(".message_media_not_supported, .open_in_eitaa"):
            text = f"{text}\n\n{BASE}{handle}/{post_id}".strip()
        if not text and not items:
            continue
        first = items[0] if items else {}
        message = IncomingMessage(
            "eitaa", handle, "channel", post_id, chat_username=handle, text=text,
            media_type=first.get("media_type", MediaType.NONE),
            media_file_id=first.get("file_id"), media_file_name=first.get("file_name"),
            album=items if len(items) > 1 else [], source_mode="eitaa_public",
            published_at=published.isoformat(),
        )
        posts.append((published, message))
    return handle, sorted(posts, key=lambda item: (item[0], int(item[1].message_id)))


def read_preview(client, username, since=None):
    handle = username.lstrip("@").lower()
    if not re.fullmatch(r"[a-z0-9_]{1,99}", handle):
        raise PlatformError("Enter a public Eitaa channel username.", code=400)
    html = fetch_public(client, BASE + handle, 4 * 1024 * 1024, ("text/html",), "Eitaa")
    return parse_preview(html, handle, since)


def download_media(url, output=None):
    if _media_url(url) != url or not url:
        raise PlatformError("The media is not hosted on Eitaa’s public file service.", code=400)
    with httpx.Client(timeout=30, trust_env=False) as client:
        return fetch_public(client, url, 50 * 1024 * 1024,
                            ("image/", "video/", "application/octet-stream"), "Eitaa", output)
