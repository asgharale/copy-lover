import hashlib
import json
import logging
import re
from datetime import date

import httpx
from django.conf import settings
from django.core.cache import cache

log = logging.getLogger(__name__)
_http = httpx.Client(timeout=settings.LLM_TIMEOUT)
_THINK = re.compile(r"<think>.*?</think>", re.S)


def providers(only: str | None = None) -> list[dict]:
    return [p for p in settings.LLM_PROVIDERS if p.get("model") and (only is None or p["name"] == only)]


def enabled() -> bool:
    return bool(providers())


def _within_budget() -> bool:
    key = f"llm:calls:{date.today():%Y%m%d}"
    cache.add(key, 0, 2 * 86400)
    try:
        return cache.incr(key) <= settings.LLM_DAILY_CALLS
    except ValueError:
        return True


def _parse_json(content: str):
    content = _THINK.sub("", content or "")
    start = content.find("{")
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(content[start:])
        return obj
    except ValueError:
        return None


def _cooldown(p: dict, seconds: int) -> None:
    cache.set(f"llm:cool:{p['name']}", 1, max(30, min(seconds, 3600)))


def _retry_after(r: httpx.Response) -> int:
    try:
        return int(float(r.headers.get("retry-after", 60)))
    except ValueError:
        return 60


def ask_json(task: str, system: str, user: str, *, max_tokens: int = 600,
             provider: str | None = None, use_cache: bool = True) -> dict | None:
    """Ask the configured providers in order; first usable JSON answer wins. None = nobody answered."""
    available = providers(provider)
    if not available:
        return None
    models = [(p["name"], p["base_url"], p["model"]) for p in available]
    request_key = json.dumps([models, task, system, user, max_tokens], ensure_ascii=False)
    ckey = "llm:resp:" + hashlib.sha1(request_key.encode()).hexdigest()
    if use_cache:
        hit = cache.get(ckey)
        if hit is not None:
            return hit
    for p in available:
        if cache.get(f"llm:cool:{p['name']}"):
            continue
        if not _within_budget():
            log.warning("LLM daily call budget exhausted")
            return None
        try:
            r = _http.post(
                f"{p['base_url']}/chat/completions",
                headers={"Authorization": f"Bearer {p['api_key']}"},
                json={"model": p["model"], "temperature": 0, "max_tokens": max_tokens,
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": user}]})
        except httpx.HTTPError as e:
            log.warning("LLM %s network error: %s", p["name"], type(e).__name__)
            _cooldown(p, 60)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            _cooldown(p, _retry_after(r))
            continue
        if r.status_code in (401, 403):
            log.error("LLM %s rejected the key/model (HTTP %s)", p["name"], r.status_code)
            _cooldown(p, 3600)
            continue
        if r.status_code >= 400:
            log.warning("LLM %s HTTP %s", p["name"], r.status_code)
            continue
        try:
            content = r.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        data = _parse_json(content)
        if data is None:
            continue
        if use_cache:
            cache.set(ckey, data, 30 * 86400)
        return data
    return None
