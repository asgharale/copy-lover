import re
from hashlib import sha256

from django.conf import settings
from django.db.models import Q
from pgvector.django import CosineDistance

from core.text import normalize
from intelligence import judges, llm
from intelligence.models import AdExample
from routing.models import AdApproval, AdKeyword
from ..context import Skip

AD_SIMILAR = 0.88     # as close as this to a known ad: skip without asking anyone
AD_GREY = 0.70        # between this and AD_SIMILAR: ask the LLM
# tune both with `eval_ai`; scores depend on the embedding model

BUILTIN_KEYWORDS = [
    "#تبلیغ", "#تبلیغات", "#ad", "#sponsored",
    "سفارش تبلیغ", "رزرو تبلیغ", "تبلیغات در کانال", "پست حمایتی",
]
_JOIN_LINK = re.compile(r"(?:ble\.ir|t\.me|eitaa\.com)/(?:\+|join)", re.I)
_MENTION = re.compile(r"@(\w{3,})")
_SIGNALS = re.compile(
    r"(تخفیف|سفارش|ثبت نام|فروش ویژه|قیمت|تومان|ریال|واتس ?اپ|تماس بگیرید|رزرو|\b09\d{9}\b|\b0\d{2}[- ]?\d{7,8}\b)")


def _contains(norm_text: str, keyword: str) -> bool:
    kw = normalize(keyword)
    return bool(kw) and re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", norm_text) is not None


def approval_key(text):
    normalized = normalize(text)
    return sha256(normalized.encode("utf-8")).hexdigest() if normalized else ""


def _foreign_mentions(ctx) -> list[str]:
    own = {h.lstrip("@").lower() for ch in (ctx.rule.source, ctx.rule.destination)
           for h in (ch.username, ch.external_id) if h}
    return [m for m in _MENTION.findall(ctx.text) if m.lower() not in own]


def _nearest_ad(ctx, fp) -> float:
    row = (AdExample.objects
           .filter(Q(owner__isnull=True) | Q(owner_id=ctx.rule.owner_id), embedding_model=fp.model)
           .annotate(dist=CosineDistance("embedding", fp.vector)).order_by("dist").first())
    return 1 - float(row.dist) if row else 0.0


def _remember(ctx, fp) -> None:
    AdExample.objects.get_or_create(
        owner_id=ctx.rule.owner_id, text_hash=fp.text_hash,
        defaults={"text": fp.text[:800], "embedding": fp.vector, "embedding_model": fp.model,
                  "origin": AdExample.Origin.AUTO})


def run(ctx):
    rule = ctx.rule
    if not rule.skip_ads:
        return
    norm = normalize(ctx.text)
    if not norm:
        return

    custom = (AdKeyword.objects
              .filter(Q(owner__isnull=True) | Q(owner_id=rule.owner_id))
              .filter(Q(channel__isnull=True) | Q(channel_id=rule.source_id))
              .values_list("keyword", flat=True))
    for kw in [*BUILTIN_KEYWORDS, *custom]:
        if _contains(norm, kw):
            raise Skip(f"ad_keyword:{kw}"[:100])
    key = approval_key(ctx.msg.text)
    if key and AdApproval.objects.filter(rule=rule, fingerprint=key).exists():
        return
    has_link = bool(_JOIN_LINK.search(ctx.text))
    signals = len(_SIGNALS.findall(norm)) + int(has_link) + int(bool(_foreign_mentions(ctx)))
    direct = ctx.msg.source_mode == "bot"
    fp = ctx.get_fp() if direct and len(norm) >= settings.DEDUP_MIN_CHARS else None
    sim = _nearest_ad(ctx, fp) if fp else 0.0
    if sim >= AD_SIMILAR:
        raise Skip(f"ad_similar:{sim:.2f}")
    if direct and signals == 0 and sim < AD_GREY:
        return

    # Public previews have no embedding history. Let the model catch ads without obvious keywords.
    if rule.use_llm and llm.enabled():
        res = judges.judge_ad(ctx.text, rule.destination.title, rule.destination.topic)
        if res is not None:
            is_ad, conf = res
            if is_ad and conf >= 0.6:
                if conf >= 0.85 and fp:
                    _remember(ctx, fp)
                raise Skip("ad_llm")
            if direct or conf >= 0.6:
                return
    if has_link or signals >= 2:
        raise Skip("ad_signals")
