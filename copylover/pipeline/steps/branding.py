def run(ctx):
    branding = getattr(ctx.rule.destination, "branding", None)   # missing -> None
    suffix = ctx.rule.suffix.strip() or (branding.signature.strip() if branding else "")
    ctx.text = "\n\n".join(part for part in (ctx.rule.prefix.strip(), ctx.text, suffix) if part)
