import re

from routing.models import CopyRule
from ..context import Skip


_MARKDOWN_LINK = re.compile(r"!?\[([^\]\n]*)\]\((?:[^()\s]|\([^()\n]*\))+\)")
_URL = re.compile(
    r"(?i)(?:<)?(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)[^\s<>\[\]،؛؟]+(?:>)?"
    r"|(?<![\w@])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:[a-z]{2,}|xn--[a-z0-9-]+)"
    r"(?![\w-])(?::\d+)?(?:[/?#][^\s<>\[\]،؛؟]*)?"
    r"|(?<![\w@])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}(?![\w-])"
    r"|(?<![\w@])@[a-z0-9_]{3,}\b"
)


def _label(match):
    return "" if match[0].startswith("!") else match[1]


def run(ctx):
    if ctx.rule.mode != CopyRule.Mode.CLEAN_TEXT:
        return
    text = _MARKDOWN_LINK.sub(_label, ctx.text)
    text = _URL.sub("", text)
    lines = [re.sub(r"[^\S\r\n]+", " ", line).strip(" \t|") for line in text.splitlines()]
    ctx.text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not ctx.text:
        raise Skip("empty_without_links")
