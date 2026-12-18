def run(ctx):
    branding = getattr(ctx.rule.destination, "branding", None)   # missing -> None
    if branding and branding.signature.strip():
        sig = branding.signature.strip()
        ctx.text = f"{ctx.text}\n\n{sig}" if ctx.text else sig