from contextlib import ExitStack
from dataclasses import dataclass

from platforms.base import MediaItem, MediaType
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


def _publish_album(ctx, client, chat, text) -> Published:
    with ExitStack() as stack:
        return _publish_album_files(ctx, client, chat, text, stack)


def _publish_album_files(ctx, client, chat, text, stack) -> Published:
    items = []
    for index, it in enumerate(ctx.msg.album, start=1):
        mt = MediaType(it["media_type"])
        items.append(MediaItem(mt, prepare_item(ctx, client, mt, it["file_id"], index, stack), it.get("file_name")))
    inline = len(text) <= client.caption_limit
    caption = text if inline else ""
    first_id = ""
    if client.can_album and len(items) > 1:
        for n in range(0, len(items), 10):                  # albums hold at most 10 items
            batch = items[n:n + 10]
            batch_caption = caption if n == 0 else ""
            if len(batch) == 1:
                item = batch[0]
                sent = [client.send_media(chat, item.media_type, item.file, batch_caption, filename=item.filename)]
            else:
                sent = client.send_album(chat, batch, batch_caption)
            first_id = first_id or sent[0].message_id
    else:
        for n, it in enumerate(items):
            s = client.send_media(chat, it.media_type, it.file, caption if n == 0 else "", filename=it.filename)
            first_id = first_id or s.message_id
    if text and not inline:
        for p in split_text(text, client.text_limit):
            client.send_text(chat, p)
    return Published(first_id, True, True)                  # several messages: edits are not synced


def publish(ctx) -> Published:
    dst = ctx.rule.destination
    msg, text = ctx.msg, ctx.text
    client = get_client(dst.bot.platform, dst.bot.token)
    chat = dst.external_id

    text_only = ctx.rule.mode == CopyRule.Mode.CLEAN_TEXT
    if msg.album and not text_only:
        return _publish_album(ctx, client, chat, text)

    if text_only or msg.media_type == MediaType.NONE:
        parts = split_text(text, client.text_limit)
        first = client.send_text(chat, parts[0])
        for p in parts[1:]:
            client.send_text(chat, p)
        return Published(first.message_id, False, len(parts) > 1)

    file = prepare_item(ctx, client, msg.media_type, msg.media_file_id)
    if len(text) <= client.caption_limit:
        sent = client.send_media(chat, msg.media_type, file, text, filename=msg.media_file_name)
        return Published(sent.message_id, True, False)
    sent = client.send_media(chat, msg.media_type, file, "", filename=msg.media_file_name)
    for p in split_text(text, client.text_limit):
        client.send_text(chat, p)
    return Published(sent.message_id, True, True)
