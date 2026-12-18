from django.core.cache import cache

from .dedup import fingerprint_text
from .models import AdExample, LineStat


def mark_wrong_removals(log) -> int:
    n = 0
    for r in log.removed_lines or []:
        if r.get("hash"):
            n += LineStat.objects.filter(channel=log.rule.source, line_hash=r["hash"]).update(
                verdict=LineStat.Verdict.CONTENT, decided_by=LineStat.DecidedBy.ADMIN)
    if n:
        cache.delete(f"sig:known:{log.rule.source_id}")
    return n


def mark_ad(log) -> bool:
    if log.source_mode != "bot":
        return False
    text = (log.preview or "").strip()
    if len(text) < 20:
        return False
    fp = fingerprint_text(text)
    _, created = AdExample.objects.get_or_create(
        owner_id=log.rule.owner_id, text_hash=fp.text_hash,
        defaults={"text": fp.text[:800], "embedding": fp.vector, "embedding_model": fp.model,
                  "origin": AdExample.Origin.ADMIN})
    return created
