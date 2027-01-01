import re

from platforms.base import MediaType
from routing.models import CopyRule
from ..context import Skip

PIN_NOTICE = re.compile(
    r"(?:سنجاق (?:کردن )?(?:پیام|پیغام)|(?:پیام|پیغام)ی?(?: [^\n]{1,100})? سنجاق شد"
    r"|(?:پیام|پیغام)ی?(?: [^\n]{1,100})? را سنجاق کرد)[.!؟]?"
)


def run(ctx):
    msg, mode = ctx.msg, ctx.rule.mode
    notice = (msg.text or "").strip(" \t\n📌\u200f\u200e").replace("ي", "ی").replace("\u200c", " ")
    if msg.media_type == MediaType.NONE and PIN_NOTICE.fullmatch(notice):
        raise Skip("pin_notice")
    if mode == CopyRule.Mode.CLEAN_TEXT:
        if not ctx.text.strip():
            raise Skip("empty")
        return
    if msg.media_type == MediaType.UNSUPPORTED:
        if msg.source_mode == "eitaa_public":
            from platforms.eitaa.account import enabled
            if not enabled(ctx.rule.source):
                raise Skip("eitaa_media_unavailable")
        else:
            raise Skip("unsupported_type")
    has_media = msg.media_type != MediaType.NONE
    if mode == CopyRule.Mode.TEXT_ONLY and has_media:
        raise Skip("mode_text_only")
    if mode == CopyRule.Mode.MEDIA_WITH_TEXT and not has_media:
        raise Skip("mode_media_only")
    if not has_media and not msg.text.strip():
        raise Skip("empty")
