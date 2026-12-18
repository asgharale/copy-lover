import hashlib
import math
import zlib
from abc import ABC, abstractmethod
from functools import lru_cache

import httpx
from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured

from core.text import normalize


class AITransientError(Exception):
    """Network or rate-limit trouble: worth retrying later."""


class Embedder(ABC):
    name: str
    dim: int

    @abstractmethod
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedder(Embedder):
    """Lexical fallback: no downloads, deterministic. For dev/tests only, NOT semantic."""

    def __init__(self, dim: int):
        self.dim, self.name = dim, f"hash-{dim}"

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for word in normalize(text).split():
            grams = [(word, 1.0)] + [(word[i:i + 3], 0.5) for i in range(max(1, len(word) - 2))]
            for tok, w in grams:
                h = zlib.crc32(tok.encode())
                vec[h % self.dim] += w if (h >> 16) & 1 else -w
        n = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / n for v in vec]

    def embed(self, texts):
        return [self._vec(t) for t in texts]


class SbertEmbedder(Embedder):
    """Local model via sentence-transformers: private, no rate limits, CPU is enough."""

    def __init__(self, model_name: str, dim: int, prefix: str = ""):
        self.name, self.dim, self.prefix, self._model = model_name, dim, prefix, None

    def embed(self, texts):
        if self._model is None:
            from sentence_transformers import SentenceTransformer   # heavy import, load lazily
            self._model = SentenceTransformer(self.name)
        vecs = self._model.encode([self.prefix + t for t in texts],
                                  normalize_embeddings=True, show_progress_bar=False)
        return [v.tolist() for v in vecs]


def _fit(vec: list[float], dim: int) -> list[float]:
    if len(vec) < dim:
        raise RuntimeError(f"embedding model returned {len(vec)} dims, EMBEDDING_DIM is {dim}")
    if len(vec) > dim:      # truncation is only valid for Matryoshka-trained models
        vec = vec[:dim]
        n = math.sqrt(sum(v * v for v in vec)) or 1.0
        vec = [v / n for v in vec]
    return vec


class RemoteEmbedder(Embedder):
    """Any OpenAI-compatible /embeddings endpoint. Vectors are cached so retries cost nothing."""

    def __init__(self, provider: dict, model: str, dim: int):
        self.provider, self.model, self.dim = provider, model, dim
        self.name = f"{provider['name']}:{model}:{dim}"

    def embed(self, texts):
        keys = [f"emb:{self.name}:{hashlib.sha1(t.encode()).hexdigest()}" for t in texts]
        out = [cache.get(k) for k in keys]
        missing = [i for i, v in enumerate(out) if v is None]
        if missing:
            vecs = self._request([texts[i] for i in missing])
            for i, v in zip(missing, vecs):
                out[i] = v
                cache.set(keys[i], v, 7 * 86400)
        return out

    def _request(self, texts):
        body = {"model": self.model, "input": texts}
        if settings.EMBEDDING_SEND_DIMENSIONS:
            body["dimensions"] = self.dim
        try:
            r = httpx.post(f"{self.provider['base_url']}/embeddings", json=body, timeout=30,
                           headers={"Authorization": f"Bearer {self.provider['api_key']}"})
        except httpx.HTTPError as e:
            raise AITransientError(type(e).__name__) from e
        if r.status_code == 429 or r.status_code >= 500:
            raise AITransientError(f"HTTP {r.status_code}")
        if r.status_code >= 400:
            raise RuntimeError(f"embedding request rejected: HTTP {r.status_code} {r.text[:200]}")
        data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
        return [_fit(d["embedding"], self.dim) for d in data]


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    backend = settings.EMBEDDING_BACKEND
    if backend == "sbert":
        return SbertEmbedder(settings.EMBEDDING_MODEL, settings.EMBEDDING_DIM, settings.EMBEDDING_PREFIX)
    if backend == "remote":
        prov = next((p for p in settings.LLM_PROVIDERS if p["name"] == settings.EMBEDDING_PROVIDER), None)
        if prov is None:
            raise ImproperlyConfigured(f"EMBEDDING_PROVIDER '{settings.EMBEDDING_PROVIDER}' has no API key set")
        return RemoteEmbedder(prov, settings.EMBEDDING_MODEL, settings.EMBEDDING_DIM)
    return HashEmbedder(settings.EMBEDDING_DIM)