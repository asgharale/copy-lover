import re


def add_video_link(ctx):
    handle = (ctx.msg.chat_username or ctx.msg.chat_id).lstrip("@")
    if not re.fullmatch(r"[a-zA-Z0-9_]{1,99}", handle) or not re.fullmatch(r"[0-9]{1,20}", ctx.msg.message_id):
        return
    link = f"https://eitaa.com/{handle}/{ctx.msg.message_id}"
    if link not in ctx.text.split():
        body = ctx.text.removesuffix(ctx.delivery_suffix).rstrip()
        ctx.text = "\n\n".join(filter(None, (body, link, ctx.delivery_suffix)))
    ctx.has_body = True


def run(ctx):
    branding = getattr(ctx.rule.destination, "branding", None)   # missing -> None
    suffix = ctx.rule.suffix.strip() or (branding.signature.strip() if branding else "")
    ctx.delivery_suffix = suffix
    ctx.text = "\n\n".join(part for part in (ctx.rule.prefix.strip(), ctx.text, suffix) if part)
