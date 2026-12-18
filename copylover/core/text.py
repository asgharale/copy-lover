import re

_MAP = str.maketrans({
    "ي": "ی", "ى": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
    **{chr(0x0660 + i): str(i) for i in range(10)},   # Arabic-Indic digits
    **{chr(0x06F0 + i): str(i) for i in range(10)},   # Persian digits
    "\u200c": " ",                                     # ZWNJ -> space
})
_DIACRITICS = re.compile("[\u064B-\u065F\u0670\u0640]")
_SPACES = re.compile(r"\s+")
_DECOR = re.compile(r"[^\w\s@./:#-]")                  # emoji, punctuation, decoration
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_REFS = re.compile(r"(?:https?://\S+|(?:ble\.ir|t\.me|eitaa\.com)/\S+|@\w+)", re.I)


def normalize(text: str) -> str:
    text = text.translate(_MAP)
    text = _DIACRITICS.sub("", text)
    return _SPACES.sub(" ", text).strip().lower()


def skeleton(line: str) -> str:
    """Comparison form of a line: normalized, emoji/punctuation removed."""
    return _SPACES.sub(" ", _DECOR.sub(" ", normalize(line))).strip()


def extract_numbers(text: str) -> list[str]:
    return sorted(set(_NUMBER.findall(normalize(text))))


def strip_refs(text: str) -> str:
    """Remove links and @mentions (they add noise to embeddings)."""
    return _SPACES.sub(" ", _REFS.sub(" ", text)).strip()
