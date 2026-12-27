import re

from intelligence.models import ChannelKeyword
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


def replace_keywords(ctx):
    """Apply source edits once, longest literal first, before the final link cleanup."""
    entries = ctx.rule.source.keywords.exclude(kind=ChannelKeyword.Kind.HINT)
    phrases = {}
    links = None
    for entry in entries:
        if entry.kind == ChannelKeyword.Kind.LINKS:
            links = entry.replacement
        elif entry.keyword:
            phrases[entry.keyword.lower()] = entry.replacement
    phrases.update(ctx.rule.replacement_pairs())
    if not phrases and links is None:
        return

    def replace(match):
        value = match[0]
        if value.lower() in phrases:
            return phrases[value.lower()]
        if _URL.fullmatch(value):
            without_scheme = re.sub(r"^https?://", "", value, flags=re.I)
            host = without_scheme.split("/")[0].split("?")[0].lower()
            return phrases.get(host, links if links is not None else value)
        return value

    alternatives = [_URL.pattern.removeprefix("(?i)")]
    for phrase in sorted(phrases, key=len, reverse=True):
        left = r"(?<!\w)" if phrase[0].isalnum() else ""
        right = r"(?!\w)" if phrase[-1].isalnum() else ""
        alternatives.append(left + re.escape(phrase) + right)
    text = _MARKDOWN_LINK.sub(_label, ctx.text)
    ctx.text = re.sub("|".join(alternatives), replace, text, flags=re.I).strip()


def run(ctx):
    if ctx.rule.mode != CopyRule.Mode.CLEAN_TEXT:
        return
    text = _MARKDOWN_LINK.sub(_label, ctx.text)
    text = _URL.sub("", text)
    lines = [re.sub(r"[^\S\r\n]+", " ", line).strip(" \t|") for line in text.splitlines()]
    ctx.text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not ctx.text:
        raise Skip("empty_without_links")
