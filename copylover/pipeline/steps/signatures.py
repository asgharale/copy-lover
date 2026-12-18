from intelligence import signatures as sig


def run(ctx):
    if not ctx.rule.replace_signature or not ctx.text:
        return
    ctx.text, ctx.removed = sig.strip_signatures(ctx.rule.source, ctx.text, allow_llm=ctx.rule.use_llm)
