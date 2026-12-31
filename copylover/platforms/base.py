from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import BinaryIO


class MediaType(StrEnum):
    NONE = "none"
    PHOTO = "photo"
    VIDEO = "video"
    ANIMATION = "animation"
    DOCUMENT = "document"
    AUDIO = "audio"
    VOICE = "voice"
    UNSUPPORTED = "unsupported"


class PlatformError(Exception):
    def __init__(self, message: str, code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after

    @property
    def is_transient(self) -> bool:
        return self.code is None or self.code == 429 or self.code >= 500


class NotSupportedError(PlatformError):
    def __init__(self, message: str = "not supported by this platform"):
        super().__init__(message, code=400)


@dataclass
class IncomingMessage:
    platform: str
    chat_id: str
    chat_type: str
    message_id: str
    chat_username: str = ""
    text: str = ""
    media_type: MediaType = MediaType.NONE
    media_file_id: str | None = None
    media_file_name: str | None = None
    media_group_id: str | None = None
    album: list = field(default_factory=list)     # [{"media_type","file_id","file_name"}] for grouped posts
    is_edit: bool = False
    raw: dict = field(default_factory=dict)
    source_mode: str = "bot"
    watch_started_at: str | None = None
    published_at: str | None = None

    def to_dict(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "raw"}
        d["media_type"] = str(self.media_type)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "IncomingMessage":
        data = dict(data)
        data["media_type"] = MediaType(data.get("media_type", "none"))
        return cls(**data)


@dataclass
class SentMessage:
    message_id: str
    is_split: bool = False


@dataclass
class MediaItem:
    media_type: MediaType
    file: bytes | BinaryIO | str  # upload data or a file_id valid for the sending bot
    filename: str | None = None


@dataclass
class CallbackEvent:
    id: str
    data: str
    chat_id: str
    message_id: str
    from_id: str


class PlatformClient(ABC):
    can_send = True
    can_receive = True
    can_edit = True
    can_album = False
    text_limit = 4096
    caption_limit = 1024

    def __init__(self, token: str):
        self.token = token

    @abstractmethod
    def get_me(self) -> dict: ...

    @abstractmethod
    def send_text(self, chat_id: str, text: str,
                  buttons: list[list[tuple[str, str]]] | None = None) -> SentMessage: ...

    @abstractmethod
    def send_media(self, chat_id: str, media_type: MediaType, file: bytes | BinaryIO | str,
                   caption: str = "", filename: str | None = None) -> SentMessage: ...

    def send_album(self, chat_id: str, items: list[MediaItem], caption: str = "") -> list[SentMessage]:
        raise NotSupportedError()

    def edit_text(self, chat_id: str, message_id: str, text: str, buttons=None) -> None:
        raise NotSupportedError()

    def edit_caption(self, chat_id: str, message_id: str, caption: str) -> None:
        raise NotSupportedError()

    def delete_message(self, chat_id: str, message_id: str) -> None:
        raise NotSupportedError()

    def download_file(self, file_id: str) -> bytes:
        raise NotSupportedError()

    def download_file_to(self, file_id: str, output: BinaryIO) -> None:
        output.write(self.download_file(file_id))

    def get_chat(self, chat_id: str) -> dict:
        raise NotSupportedError()

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        raise NotSupportedError()

    def set_webhook(self, url: str) -> None:
        raise NotSupportedError()

    def delete_webhook(self) -> None:
        raise NotSupportedError()

    def get_updates(self, offset: int = 0, timeout: int = 0) -> list[dict]:
        raise NotSupportedError()


class UpdateParser(ABC):
    @abstractmethod
    def parse(self, payload: dict) -> IncomingMessage | None: ...

    @abstractmethod
    def update_id(self, payload: dict) -> int | None: ...

    def parse_callback(self, payload: dict) -> CallbackEvent | None:
        return None
