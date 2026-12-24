import difflib
import hashlib
import math
import re
from dataclasses import dataclass

from django.core.cache import cache
from django.db.models import F
from django.utils import timezone

from core.text import normalize, skeleton
from . import judges, llm
from .models import ChannelKeyword, ChannelProfile, LineStat, MLWeights

MAX_LINE_LEN = 150
MIN_SKELETON = 2
TAIL_LINES = 3
HEAD_LINES = 2
REMOVE_THRESHOLD = 0.70
AMBIGUOUS_LOW = 0.35
FUZZY_THRESHOLD = 0.80

FEATURES = ["freq", "repeat", "tail", "ref", "keyword", "cta", "name", "short"]
DEFAULT_WEIGHTS = {"bias": -5.0, "freq": 6.0, "repeat": 1.5, "tail": 1.0, "ref": 1.5,
                   "keyword": 3.0, "cta": 2.0, "name": 2.0, "short": 0.8}

_MENTION = re.compile(r"@\w{3,}")
_LINK = re.compile(r"(?:https?://)?(?:ble\.ir|t\.me|eitaa\.com)/\S+", re.I)
_CTA = [skeleton(p) for p in (
    "عضو شوید", "عضو شو", "دنبال کنید", "دنبال کن", "بپیوندید", "بپیوند", "ما را در",
    "عضویت در", "کانال ما", "join us", "follow us", "subscribe")]


def line_hash(sk: str) -> str:
    return hashlib.sha1(sk.encode()).hexdigest()


def messages_seen(channel) -> int:
    return ChannelProfile.objects.filter(channel=channel).values_list("messages_seen", flat=True).first() or 0


# ---- learning from every incoming message ---------------------------------

def record_message(channel, text: str) -> None:
    """Count how often each line appears in this source channel (called once per message)."""
    profile, _ = ChannelProfile.objects.get_or_create(channel=channel)
    ChannelProfile.objects.filter(pk=profile.pk).update(messages_seen=F("messages_seen") + 1)
    lines = [l for l in text.replace("\r\n", "\n").split("\n") if l.strip()]
    n, done = len(lines), set()
    for i, line in enumerate(lines):
        sk = skeleton(line)
        if len(sk) < MIN_SKELETON or len(line) > MAX_LINE_LEN:
            continue
        h = line_hash(sk)
        if h in done:
            continue
        done.add(h)
        stat, _ = LineStat.objects.get_or_create(
            channel=channel, line_hash=h,
            defaults={"skeleton": sk[:300], "sample": line.strip()[:300]})
        LineStat.objects.filter(pk=stat.pk).update(
            count=F("count") + 1,
            tail_count=F("tail_count") + (1 if i >= n - TAIL_LINES else 0),
            head_count=F("head_count") + (1 if i < HEAD_LINES else 0),
            last_seen=timezone.now())


# ---- scoring ---------------------------------------------------------------

def get_weights() -> dict:
    w = cache.get("sig:weights")
    if w is None:
        row = MLWeights.objects.filter(name="signature").first()
        w = {**DEFAULT_WEIGHTS, **(row.weights if row else {})}
        cache.set("sig:weights", w, 300)
    return w


def channel_hints(channel) -> tuple[list[str], set[str]]:
    keywords = (ChannelKeyword.objects.filter(channel=channel, kind=ChannelKeyword.Kind.HINT).order_by("pk")
                .values_list("keyword", flat=True)[:ChannelKeyword.MAX_PER_CHANNEL])
    kws = [skeleton(k) for k in keywords]
    names = {skeleton(v.lstrip("@")) for v in (channel.title, channel.username, channel.external_id) if v}
    return [k for k in kws if len(k) >= 3], {n for n in names if len(n) >= 3 and not n.lstrip("-").isdigit()}


def line_features(line, stat, seen, kws, names) -> dict:
    count = stat.count if stat else 0
    sk = skeleton(line)
    conf = min(1.0, seen / 20)                     # trust frequency only after ~20 messages
    return {
        "freq": min(1.0, count / seen) * conf if seen else 0.0,
        "repeat": min(count, 10) / 10,
        "tail": (stat.tail_count / count) if stat and count else 0.0,
        "ref": 1.0 if (_MENTION.search(line) or _LINK.search(line)) else 0.0,
        "keyword": 1.0 if any(k in sk for k in kws) else 0.0,
        "cta": 1.0 if any(c in sk for c in _CTA) else 0.0,
        "name": 1.0 if any(n in sk for n in names) else 0.0,
        "short": 1.0 if len(line) <= 80 else 0.0,
    }


def score(features: dict, weights: dict) -> float:
    z = weights["bias"] + sum(weights[k] * features[k] for k in FEATURES)
    return 1 / (1 + math.exp(-z))


# ---- removal ---------------------------------------------------------------
KEEP, REMOVE, ASK = "keep", "remove", "ask"
MAX_LLM_LINES = 4


def scrub_own_refs(line: str, channel) -> str:
    """Remove the source channel's own @handle / links from a line."""
    handles = {h.lstrip("@").lower() for h in (channel.username, channel.external_id)
               if h and not h.lstrip("@").lstrip("-").isdigit()}
    for h in handles:
        line = re.sub(rf"(?:https?://)?(?:ble\.ir|t\.me|eitaa\.com)/{re.escape(h)}\S*", "", line, flags=re.I)
        line = re.sub(rf"@{re.escape(h)}\b", "", line, flags=re.I)
    return line


def _matches_pattern(line, patterns) -> bool:
    norm = normalize(line)
    for p in patterns:
        if p.is_regex:
            try:
                if re.search(p.pattern, line) or re.search(p.pattern, norm):
                    return True
            except re.error:
                continue
        elif normalize(p.pattern) in norm:
            return True
    return False


def strip_manual_signatures(channel, text):
    lines = text.splitlines()
    if sum(bool(line.strip()) for line in lines) <= 1:
        return text.strip(), []
    patterns = list(channel.signature_patterns.filter(is_active=True))
    kept, removed = [], []
    for line in lines:
        cleaned = scrub_own_refs(line, channel)
        if line.strip() and _matches_pattern(line, patterns):
            removed.append({"line": line, "reason": "pattern"})
        elif line != cleaned and not re.sub(r"[\W_]+", "", cleaned):
            removed.append({"line": line, "reason": "own_ref"})
        else:
            kept.append(cleaned)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), removed


def _known_signatures(channel) -> list[str]:
    key = f"sig:known:{channel.pk}"
    v = cache.get(key)
    if v is None:
        v = list(LineStat.objects.filter(channel=channel, verdict=LineStat.Verdict.SIGNATURE)
                 .values_list("skeleton", flat=True)[:300])
        cache.set(key, v, 60)
    return v


def _fuzzy_known(channel, sk) -> bool:
    return any(difflib.SequenceMatcher(None, sk, k).ratio() >= FUZZY_THRESHOLD
               for k in _known_signatures(channel))


def _save_verdict(channel, line, sk, is_signature: bool) -> None:
    stat, _ = LineStat.objects.get_or_create(
        channel=channel, line_hash=line_hash(sk),
        defaults={"skeleton": sk[:300], "sample": line.strip()[:300]})
    LineStat.objects.filter(pk=stat.pk).exclude(decided_by=LineStat.DecidedBy.ADMIN).update(
        verdict=LineStat.Verdict.SIGNATURE if is_signature else LineStat.Verdict.CONTENT,
        decided_by=LineStat.DecidedBy.LLM)
    cache.delete(f"sig:known:{channel.pk}")


@dataclass
class _Ctx:
    patterns: list
    weights: dict
    kws: list
    names: set
    seen: int


def _classify(channel, line, work, sk, stat, c: _Ctx) -> tuple[str, str, float]:
    if stat and stat.verdict == LineStat.Verdict.SIGNATURE:
        return REMOVE, "verdict", 1.0
    if stat and stat.verdict == LineStat.Verdict.CONTENT:
        return KEEP, "", 0.0
    if len(line) > MAX_LINE_LEN:
        return KEEP, "", 0.0
    if _matches_pattern(line, c.patterns):
        return REMOVE, "pattern", 1.0
    s = score(line_features(work, stat, c.seen, c.kws, c.names), c.weights)
    if s >= REMOVE_THRESHOLD:
        return REMOVE, "score", s
    if len(sk) <= 100 and _fuzzy_known(channel, sk):
        return REMOVE, "fuzzy", s
    if s >= AMBIGUOUS_LOW:
        return ASK, "ambiguous", s
    return KEEP, "", s


def strip_signatures(channel, text: str, allow_llm: bool = True) -> tuple[str, list[dict]]:
    """Remove signature lines anywhere in the text. Returns (clean_text, removed_lines)."""
    lines = text.replace("\r\n", "\n").split("\n")
    nonempty = [l for l in lines if l.strip()]
    if len(nonempty) <= 1:
        return text.strip(), []           # never strip a single-line message

    hashes = {}
    for l in nonempty:
        sk = skeleton(l)
        if len(sk) >= MIN_SKELETON:
            hashes[l] = line_hash(sk)
    stats = {s.line_hash: s for s in LineStat.objects.filter(channel=channel, line_hash__in=list(hashes.values()))}
    kws, names = channel_hints(channel)
    c = _Ctx(list(channel.signature_patterns.filter(is_active=True)), get_weights(), kws, names,
             messages_seen(channel))

    decisions, ask = {}, []
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        work = scrub_own_refs(line, channel)
        if work != line and not re.sub(r"[\W_]+", "", work):       # nothing left but our own @handle/link
            decisions[i] = (REMOVE, "own_ref", 1.0)
            continue
        d = _classify(channel, line, work, skeleton(line), stats.get(hashes.get(line)), c)
        decisions[i] = d
        if d[0] == ASK:
            ask.append(i)

    if ask and allow_llm and llm.enabled():       # one batched call per post
        verdicts = judges.judge_signature_lines(
            channel.title, channel.username or channel.external_id, kws, lines, ask[:MAX_LLM_LINES])
        for i, is_sig in (verdicts or {}).items():
            _save_verdict(channel, lines[i], skeleton(lines[i]), is_sig)
            decisions[i] = (REMOVE if is_sig else KEEP, "llm", decisions[i][2])

    kept, removed = [], []
    for i, line in enumerate(lines):
        if not line.strip():
            kept.append(line)
            continue
        decision, reason, s = decisions[i]
        if decision == REMOVE:
            removed.append({"line": line, "hash": hashes.get(line), "reason": reason, "score": round(s, 2)})
        else:
            kept.append(scrub_own_refs(line, channel))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip(), removed
