import hashlib
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from pgvector.django import CosineDistance

from core.text import extract_numbers, skeleton, strip_refs
from . import judges, llm
from .embeddings import get_embedder
from .models import MessageFingerprint

GREY_MARGIN = 0.08     # below the threshold by this much, ask the LLM instead of ignoring
SURE_MARGIN = 0.12     # above the threshold by this much, no need to ask anyone


@dataclass
class Fingerprint:
    text: str
    text_hash: str
    numbers: list
    vector: list
    model: str


@dataclass
class DupResult:
    similarity: float
    match: MessageFingerprint
    exact: bool


def fingerprint_text(text: str) -> Fingerprint:
    emb = get_embedder()
    vec = emb.embed([strip_refs(text)[:1500]])[0]
    if len(vec) != settings.EMBEDDING_DIM:
        raise ImproperlyConfigured(f"{emb.name} returns {len(vec)} dims, EMBEDDING_DIM={settings.EMBEDDING_DIM}")
    return Fingerprint(text, hashlib.sha1(skeleton(text).encode()).hexdigest(),
                       extract_numbers(text), vec, emb.name)


def adjust_for_numbers(sim: float, a: list, b: list) -> float:
    """'A 2-1 B' and 'A 3-0 B' embed almost identically; different numbers mean different news."""
    sa, sb = set(a), set(b)
    if sa and sb:
        sim -= 0.2 * (1 - len(sa & sb) / len(sa | sb))
    return sim


def find_candidate(channel, fp: Fingerprint, window_days: int, floor: float,
                   exclude_message_id: str = "", pending_only: bool = False) -> DupResult | None:
    since = timezone.now() - timedelta(days=window_days)
    qs = MessageFingerprint.objects.filter(channel=channel, created_at__gte=since)
    if exclude_message_id:
        qs = qs.exclude(message_id=exclude_message_id)
    if pending_only:
        qs = qs.filter(origin=MessageFingerprint.Origin.PENDING,
                       pending__status="pending")
    exact = qs.filter(text_hash=fp.text_hash).first()
    if exact:
        return DupResult(1.0, exact, True)
    best = None
    rows = (qs.filter(embedding_model=fp.model)
            .annotate(dist=CosineDistance("embedding", fp.vector)).order_by("dist")[:3])
    for r in rows:
        sim = adjust_for_numbers(1 - float(r.dist), fp.numbers, r.numbers)
        if best is None or sim > best.similarity:
            best = DupResult(sim, r, False)
    return best if best and best.similarity >= floor else None


def is_duplicate(cand: DupResult, fp: Fingerprint, threshold: float, allow_llm: bool) -> bool:
    sim = cand.similarity
    if cand.exact or sim >= min(0.95, threshold + SURE_MARGIN):
        return True
    if allow_llm and llm.enabled():
        rel = judges.judge_duplicate(fp.text, cand.match.text_sample)
        if rel is not None:
            return rel == "same"      # 'update' and 'different' both mean: share it
    return sim >= threshold


def store(channel, message_id: str, origin: str, fp: Fingerprint) -> MessageFingerprint:
    obj, _ = MessageFingerprint.objects.update_or_create(
        channel=channel, message_id=message_id,
        defaults={"origin": origin, "text_hash": fp.text_hash, "text_sample": fp.text[:800],
                  "numbers": fp.numbers, "embedding": fp.vector, "embedding_model": fp.model,
                  "created_at": timezone.now()})
    return obj


def strip_own_signature(channel, text: str) -> str:
    branding = getattr(channel, "branding", None)
    sig = branding.signature.strip() if branding else ""
    return text.replace(sig, "").strip() if sig else text
