from intelligence import signatures as sig


def run(ctx):
    if not ctx.rule.replace_signature or not ctx.text:
        return
    if ctx.msg.source_mode == "bot":
        ctx.text, ctx.removed = sig.strip_signatures(ctx.rule.source, ctx.text, allow_llm=ctx.rule.use_llm)
    else:
        ctx.text, ctx.removed = sig.strip_manual_signatures(ctx.rule.source, ctx.text)
