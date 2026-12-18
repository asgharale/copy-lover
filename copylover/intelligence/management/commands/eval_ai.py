import json
import math
import time

from django.core.management.base import BaseCommand, CommandError

from core.text import extract_numbers
from intelligence import dedup as dd, judges, llm
from intelligence.embeddings import get_embedder


def cos(a, b):
    na, nb = math.sqrt(sum(x * x for x in a)) or 1, math.sqrt(sum(x * x for x in b)) or 1
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


class Command(BaseCommand):
    help = "Score the embedder and each LLM provider on your labeled cases (see eval_cases.example.json)."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--provider")
        parser.add_argument("--delay", type=float, default=1.0, help="seconds between calls (free-tier limits)")
        parser.add_argument("--skip-llm", action="store_true")

    def handle(self, *args, **o):
        with open(o["file"], encoding="utf-8") as f:
            cases = json.load(f)
        self.embeddings(cases.get("dup", []))
        if o["skip_llm"]:
            return
        provs = llm.providers(o["provider"])
        if not provs:
            raise CommandError("no LLM provider with a model set (see llm_models)")
        for p in provs:
            self.stdout.write(f"\n== {p['name']} / {p['model']}")
            opts = {"provider": p["name"], "use_cache": False}
            self.signatures(cases.get("signature", []), opts, o["delay"])
            self.ads(cases.get("ad", []), opts, o["delay"])
            self.dups(cases.get("dup", []), opts, o["delay"])

    def embeddings(self, cases):
        if not cases:
            return
        emb = get_embedder()
        self.stdout.write(f"embedder: {emb.name}" + ("  (hash = NOT semantic, results are meaningless)"
                                                      if emb.name.startswith("hash") else ""))
        sims = {}
        for c in cases:
            va, vb = emb.embed([c["a"], c["b"]])
            s = dd.adjust_for_numbers(cos(va, vb), extract_numbers(c["a"]), extract_numbers(c["b"]))
            sims.setdefault(c["relation"], []).append(s)
        for rel, v in sims.items():
            self.stdout.write(f"  {rel:9} n={len(v)} min={min(v):.2f} avg={sum(v) / len(v):.2f} max={max(v):.2f}")
        pairs = [(s, rel == "same") for rel, v in sims.items() for s in v]
        if len({d for _, d in pairs}) == 2:
            t, acc = max(((t, sum((s >= t) == d for s, d in pairs) / len(pairs))
                          for t in sorted({s for s, _ in pairs})), key=lambda x: (x[1], x[0]))
            self.stdout.write(f"  best threshold for 'same': {t:.2f} (accuracy {acc:.2f}) -> set per rule")

    def signatures(self, cases, opts, delay):
        right = total = 0
        for c in cases:
            lines = c["lines"]
            got = judges.judge_signature_lines(c["channel"], c.get("handle", ""), c.get("keywords", []),
                                               lines, list(range(len(lines))), **opts)
            time.sleep(delay)
            if got is None:
                self.stdout.write("  signature: no answer")
                continue
            for i in range(len(lines)):
                total += 1
                ok = got[i] == (i in set(c["signature_lines"]))
                right += ok
                if not ok:
                    self.stdout.write(f"  x line {i}: {lines[i][:60]}")
        if total:
            self.stdout.write(f"  signature lines: {right}/{total}")

    def ads(self, cases, opts, delay):
        right = total = 0
        for c in cases:
            res = judges.judge_ad(c["text"], c.get("channel", ""), c.get("topic", ""), **opts)
            time.sleep(delay)
            total += 1
            if res is not None and res[0] == c["ad"]:
                right += 1
            else:
                self.stdout.write(f"  x ad: {c['text'][:60]} -> {res}")
        if total:
            self.stdout.write(f"  ads: {right}/{total}")

    def dups(self, cases, opts, delay):
        right = total = 0
        for c in cases:
            rel = judges.judge_duplicate(c["a"], c["b"], **opts)
            time.sleep(delay)
            total += 1
            if rel == c["relation"]:
                right += 1
            else:
                self.stdout.write(f"  x dup: expected {c['relation']}, got {rel}: {c['a'][:50]}")
        if total:
            self.stdout.write(f"  duplicates: {right}/{total}")
