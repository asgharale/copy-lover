from django.conf import settings
from django.db.models import F

from core.locks import dest_lock
from core.text import normalize
from intelligence import dedup as dd
from intelligence.models import MessageFingerprint as FP, PendingShare
from routing.models import CopyRule
from ..context import Awaiting, Skip


def run(ctx) -> int | None:
    """Returns the candidate fingerprint id (promoted to PUBLISHED after sending), or None."""
    text = ctx.text.strip()
    if len(normalize(text)) < settings.DEDUP_MIN_CHARS:
        return None
    fp = ctx.get_fp()
    if fp is None:               # embedding service down: proceed without duplicate check
        return None
    rule, msg, dest = ctx.rule, ctx.msg, ctx.rule.destination
    own_id = f"src:{rule.pk}:{msg.message_id}"

    with dest_lock(f"dedup:{dest.pk}"):
        if rule.dedup_policy != CopyRule.DedupPolicy.OFF and not ctx.force:
            floor = rule.dedup_threshold - dd.GREY_MARGIN
            cand = dd.find_candidate(dest, fp, rule.dedup_window_days, floor,
                                     exclude_message_id=own_id, pending_only=True)
            if cand and dd.is_duplicate(cand, fp, rule.dedup_threshold, allow_llm=rule.use_llm):
                matched = PendingShare.objects.filter(
                    fingerprint=cand.match, status=PendingShare.Status.PENDING,
                ).update(similar_count=F("similar_count") + 1)
                if matched:
                    raise Skip("dup_of_pending")
            cand = dd.find_candidate(dest, fp, rule.dedup_window_days, floor, exclude_message_id=own_id)
            if cand and dd.is_duplicate(cand, fp, rule.dedup_threshold, allow_llm=rule.use_llm):
                if rule.dedup_policy == CopyRule.DedupPolicy.SKIP:
                    raise Skip(f"duplicate:{cand.similarity:.2f}")
                stored = dd.store(dest, own_id, FP.Origin.PENDING, fp)
                pending = PendingShare.objects.create(
                    rule=rule, source_message_id=msg.message_id, msg_data=msg.to_dict(),
                    final_text=text, fingerprint=stored, match=cand.match,
                    match_text=cand.match.text_sample, similarity=cand.similarity)
                raise Awaiting(pending.pk)
        return dd.store(dest, own_id, FP.Origin.CANDIDATE, fp).pk
