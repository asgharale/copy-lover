from platforms.base import MediaType
from .context import Skip
from .steps import ads, branding, clean_text, signatures


def analyze_text(ctx, *, approved_ad=False) -> None:
    signatures.run(ctx)      # strip footers first, so an invite-link footer isn't mistaken for an ad
    if not approved_ad:
        ads.run(ctx)
    clean_text.replace_keywords(ctx)
    clean_text.run(ctx)
    if ctx.msg.media_type == MediaType.NONE and not ctx.text.strip():
        raise Skip("empty_after_strip")


def format_for_destination(ctx):
    clean_text.run(ctx)
    ctx.has_body = bool(ctx.text.strip())
    branding.run(ctx)
    clean_text.run(ctx)
