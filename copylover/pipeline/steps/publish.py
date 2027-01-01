from contextlib import ExitStack
from dataclasses import dataclass
from tempfile import TemporaryFile

from asgiref.sync import async_to_sync

from platforms.base import MediaItem, MediaType, PlatformError
from ..context import Skip
from platforms.registry import get_client
from routing.models import CopyRule
from .media import prepare_item


@dataclass
class Published:
    message_id: str
    has_media: bool
    is_split: bool


def split_text(text: str, limit: int) -> list[str]:
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return parts or [""]


def _send_text(client, chat, text):
    parts = split_text(text, client.text_limit)
    first = client.send_text(chat, parts[0])
    for part in parts[1:]:
        client.send_text(chat, part)
    return Published(first.message_id, False, len(parts) > 1)


def _caption_only(ctx, client, chat):
    if not ctx.has_body or not ctx.text.strip():
        raise Skip("logo_only")
    return _send_text(client, chat, ctx.text)


def _is_sticker(msg, filename):
    # Only these adapters assign the name from actual sticker metadata.
    return msg.source_mode in ("eitaa_public", "rubika_account") and filename in ("sticker.png", "sticker.webp")


def _batches(items, can_album):
    batch = []
    for item in items:
        groupable = can_album and item.media_type in (MediaType.PHOTO, MediaType.VIDEO)
        if batch and (not groupable or len(batch) == 10):
            yield batch
            batch = []
        if groupable:
            batch.append(item)
        else:
            yield [item]
    if batch:
        yield batch


def _publish_album_files(ctx, client, chat, stack) -> Published:
    # Eitaayar has no native albums. Select before fetching or filtering any files.
    album = ctx.msg.album[:1] if ctx.rule.destination.bot.platform == "eitaa" else ctx.msg.album
    items = []
    reader_ids = {}
    if ctx.msg.source_mode == "eitaa_public" and any(
            not it.get("file_id") and it["media_type"] == MediaType.VIDEO for it in album):
        from platforms.eitaa import account
        if account.enabled(ctx.rule.source):
            # Group verification needs the original membership, even for one selected video.
            reader_ids = async_to_sync(account.album_ids)(ctx.rule.source, ctx.msg.message_id, ctx.msg.album)
    for index, it in enumerate(album, start=1):
        mt = MediaType(it["media_type"])
        name = it.get("file_name")
        stream = None
        if index in reader_ids:
            stream = stack.enter_context(TemporaryFile())
            mt, name = async_to_sync(account.download)(ctx.rule.source, reader_ids[index], stream)
        file = prepare_item(ctx, client, mt, it["file_id"], index, stack, stream,
                            sticker=_is_sticker(ctx.msg, name))
        if file is not None:
            items.append(MediaItem(mt, file, name))
    if not items:
        if ctx.msg.source_mode == "eitaa_public" and not reader_ids and any(
                it["media_type"] == MediaType.VIDEO and not it["file_id"] for it in album):
            raise Skip("eitaa_media_unavailable")
        return _caption_only(ctx, client, chat)
    text = ctx.text
    caption, *rest = split_text(text, client.caption_limit)
    first_id = ""
    delivered = 0
    try:
        for batch in _batches(items, client.can_album):
            batch_caption = caption if not delivered else ""
            if len(batch) == 1:
                item = batch[0]
                sent = [client.send_media(chat, item.media_type, item.file, batch_caption, filename=item.filename)]
            else:
                sent = client.send_album(chat, batch, batch_caption)
            first_id = first_id or sent[0].message_id
            delivered += len(batch)
        for part in rest:
            client.send_text(chat, part)
    except PlatformError as exc:
        if delivered:
            # Retrying the whole job would duplicate delivered files.
            raise PlatformError(f"ارسال آلبوم پس از {delivered} فایل متوقف شد: {exc}", code=400) from exc
        raise
    return Published(first_id, True, delivered > 1 or bool(rest) or sent[0].is_split)


def publish(ctx) -> Published:
    dst = ctx.rule.destination
    msg, text = ctx.msg, ctx.text
    client = get_client(dst.bot.platform, dst.bot.token)
    chat = dst.external_id

    text_only = ctx.rule.mode == CopyRule.Mode.CLEAN_TEXT
    if msg.album and not text_only:
        with ExitStack() as stack:
            return _publish_album_files(ctx, client, chat, stack)

    branding = getattr(ctx.rule.source, "branding", None)
    check_sticker = (_is_sticker(msg, msg.media_file_name) and branding
                     and any(getattr(branding, name) for name in branding.STICKER_FILTERS))
    if (text_only and not check_sticker) or msg.media_type == MediaType.NONE:
        return _send_text(client, chat, text)

    if msg.source_mode == "rubika_account":
        from platforms.rubika.account import download_media
        with TemporaryFile() as stream:
            download_media(ctx.rule.source.external_id, msg.chat_id, msg.media_file_id, msg.media_type, stream)
            return _publish_single(ctx, client, chat, stream)

    if msg.source_mode == "eitaa_public" and msg.media_type in (MediaType.VIDEO, MediaType.UNSUPPORTED):
        from platforms.eitaa import account
        from platforms.eitaa.public_preview import download_media
        with TemporaryFile() as stream:
            if msg.media_file_id:
                try:
                    download_media(msg.media_file_id, output=stream)
                except PlatformError as error:
                    if error.code not in (404, 410, 502) or not account.enabled(ctx.rule.source):
                        raise
                    stream.seek(0)
                    stream.truncate()
                else:
                    return _publish_single(ctx, client, chat, stream)
            if not account.enabled(ctx.rule.source):
                raise Skip("eitaa_media_unavailable")
            msg.media_type, msg.media_file_name = async_to_sync(account.download)(ctx.rule.source, msg.message_id, stream)
            return _publish_single(ctx, client, chat, stream)
    return _publish_single(ctx, client, chat)


def _publish_single(ctx, client, chat, reader_file=None):
    msg, text = ctx.msg, ctx.text
    file = prepare_item(ctx, client, msg.media_type, msg.media_file_id, reader_file=reader_file,
                        sticker=_is_sticker(msg, msg.media_file_name))
    if ctx.rule.mode == CopyRule.Mode.CLEAN_TEXT:
        return _send_text(client, chat, text)
    if file is None:
        return _caption_only(ctx, client, chat)
    if len(text) <= client.caption_limit:
        sent = client.send_media(chat, msg.media_type, file, text, filename=msg.media_file_name)
        return Published(sent.message_id, True, sent.is_split)
    sent = client.send_media(chat, msg.media_type, file, "", filename=msg.media_file_name)
    try:
        for p in split_text(text, client.text_limit):
            client.send_text(chat, p)
    except PlatformError as exc:
        raise PlatformError(f"فایل ارسال شد ولی ارسال متن آن ناموفق بود: {exc}", code=400) from exc
    return Published(sent.message_id, True, True)
