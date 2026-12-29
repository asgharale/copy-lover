from dataclasses import dataclass, field

from platforms.base import IncomingMessage


class Skip(Exception):
    """A step decided not to copy this message."""
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Awaiting(Exception):
    """Possible duplicate: waiting for the admin's decision."""
    def __init__(self, pending_id: int):
        super().__init__(f"awaiting {pending_id}")
        self.pending_id = pending_id


@dataclass
class Context:
    rule: "CopyRule"            # noqa: F821
    msg: IncomingMessage
    text: str = ""
    removed: list = field(default_factory=list)
    logo_matches: list = field(default_factory=list)
    caption_references: dict = field(default_factory=dict)
    has_body: bool = True
    delivery_suffix: str = field(default="", init=False)
    force: bool = False         # admin approved: skip the duplicate check
    fp_failed: bool = False
    _fp: object = None

    def __post_init__(self):
        self.text = self.msg.text or ""

    def get_fp(self):
        """Embedding of the cleaned text, computed once and shared by the ad and duplicate steps."""
        if self._fp is None and not self.fp_failed:
            from intelligence import dedup
            from intelligence.embeddings import AITransientError
            try:
                self._fp = dedup.fingerprint_text(self.text)
            except AITransientError:
                self.fp_failed = True
        return self._fp
