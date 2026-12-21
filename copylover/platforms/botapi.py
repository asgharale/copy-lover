import json

import httpx

from .base import (CallbackEvent, IncomingMessage, MediaItem, MediaType, PlatformClient,
                   PlatformError, SentMessage, UpdateParser)

_MEDIA = {
    MediaType.PHOTO: ("sendPhoto", "photo", "photo.jpg"),
    MediaType.VIDEO: ("sendVideo", "video", "video.mp4"),
    MediaType.ANIMATION: ("sendAnimation", "animation", "anim.mp4"),
    MediaType.DOCUMENT: ("sendDocument", "document", "file"),
    MediaType.AUDIO: ("sendAudio", "audio", "audio.mp3"),
    MediaType.VOICE: ("sendVoice", "voice", "voice.ogg"),
}
_UNSUPPORTED = ("sticker", "contact", "location", "invoice", "venue", "poll", "dice", "video_note", "game")


def _cid(chat_id):
    s = str(chat_id)
    return int(s) if s.lstrip("-").isdigit() else s


class BotApiClient(PlatformClient):
    """Shared implementation for Telegram-style Bot APIs (Bale, Telegram)."""
    api_base = ""
    can_album = True
    _clients: dict = {}                     # one pooled httpx client per subclass

    @classmethod
    def http(cls) -> httpx.Client:
        if cls not in BotApiClient._clients:
            BotApiClient._clients[cls] = httpx.Client(**cls.client_kwargs())
        return BotApiClient._clients[cls]

    @classmethod
    def client_kwargs(cls) -> dict:
        return {"timeout": 60}

    def webhook_params(self, url: str) -> dict:
        return {"url": url}

    def updates_params(self) -> dict:
        return {}

    def _redact(self, text) -> str:
        return str(text).replace(self.token, "***")      # httpx errors contain the URL, i.e. the token

    def _call(self, method: str, params: dict | None = None, files: dict | None = None):
        url = f"{self.api_base}/bot{self.token}/{method}"
        params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            if files:
                data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
                r = self.http().post(url, data=data, files=files)
            else:
                r = self.http().post(url, json=params)
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PlatformError(f"{type(self).__name__} transport error: {self._redact(e)}") from e
        if not body.get("ok"):
            raise PlatformError(
                body.get("description", "unknown error"),
                code=body.get("error_code") or r.status_code,
                retry_after=(body.get("parameters") or {}).get("retry_after"))
        return body["result"]

    def get_me(self):
        return self._call("getMe")

    def get_chat(self, chat_id):
        return self._call("getChat", {"chat_id": _cid(chat_id)})


    def send_media(self, chat_id, media_type, file, caption="", filename=None):
        method, field, default_name = _MEDIA[media_type]
        params = {"chat_id": _cid(chat_id), "caption": caption[: self.caption_limit]}
        if not isinstance(file, str):
            res = self._call(method, params, files={field: (filename or default_name, file)})
        else:
            res = self._call(method, {**params, field: file})
        return SentMessage(str(res["message_id"]))

    def send_album(self, chat_id, items: list[MediaItem], caption=""):
        media, files = [], {}
        for i, it in enumerate(items[:10]):
            kind = "video" if it.media_type == MediaType.VIDEO else "photo"
            entry = {"type": kind}
            if not isinstance(it.file, str):
                name = f"f{i}"
                files[name] = (it.filename or f"{name}.{'mp4' if kind == 'video' else 'jpg'}", it.file)
                entry["media"] = f"attach://{name}"
            else:
                entry["media"] = it.file
            if i == 0 and caption:
                entry["caption"] = caption[: self.caption_limit]
            media.append(entry)
        res = self._call("sendMediaGroup", {"chat_id": _cid(chat_id), "media": media}, files=files or None)
        return [SentMessage(str(m["message_id"])) for m in res]


    def edit_caption(self, chat_id, message_id, caption):
        self._call("editMessageCaption", {"chat_id": _cid(chat_id), "message_id": int(message_id),
                                          "caption": caption[: self.caption_limit]})

    def delete_message(self, chat_id, message_id):
        self._call("deleteMessage", {"chat_id": _cid(chat_id), "message_id": int(message_id)})

    def answer_callback(self, callback_id, text=""):
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def download_file(self, file_id):
        from io import BytesIO

        with BytesIO() as output:
            self.download_file_to(file_id, output)
            return output.getvalue()

    def download_file_to(self, file_id, output):
        info = self._call("getFile", {"file_id": file_id})
        try:
            with self.http().stream("GET", f"{self.api_base}/file/bot{self.token}/{info['file_path']}") as response:
                response.raise_for_status()
                for block in response.iter_bytes(chunk_size=64 * 1024):
                    output.write(block)
        except httpx.HTTPError as e:
            raise PlatformError(f"download error: {self._redact(e)}") from e

    def set_webhook(self, url):
        self._call("setWebhook", self.webhook_params(url))

    def delete_webhook(self):
        self._call("deleteWebhook")

    def get_updates(self, offset=0, timeout=0):
        return self._call("getUpdates", {"offset": offset, "timeout": timeout, "limit": 100,
                                         **self.updates_params()})

    @staticmethod
    def _inline(buttons) -> dict:
        return {"inline_keyboard": [[{"text": l, "callback_data": d} for l, d in row] for row in buttons]}

    def send_text(self, chat_id, text, buttons=None):
        params = {"chat_id": _cid(chat_id), "text": text[: self.text_limit]}
        if buttons:
            params["reply_markup"] = self._inline(buttons)
        return SentMessage(str(self._call("sendMessage", params)["message_id"]))

    def send_with_markup(self, chat_id, text, reply_markup: dict):
        """For reply keyboards (contact button) and keyboard removal."""
        res = self._call("sendMessage", {"chat_id": _cid(chat_id), "text": text[: self.text_limit],
                                         "reply_markup": reply_markup})
        return SentMessage(str(res["message_id"]))

    def edit_text(self, chat_id, message_id, text, buttons=None):
        params = {"chat_id": _cid(chat_id), "message_id": int(message_id), "text": text[: self.text_limit]}
        params["reply_markup"] = self._inline(buttons or [])
        self._call("editMessageText", params)

    def set_commands(self, commands: list[tuple[str, str]]):
        self._call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})


class BotApiParser(UpdateParser):
    platform = ""

    def update_id(self, payload):
        return payload.get("update_id")

    def parse(self, payload):
        is_edit = False
        msg = payload.get("message") or payload.get("channel_post")
        if msg is None:
            msg = payload.get("edited_message") or payload.get("edited_channel_post")
            is_edit = msg is not None
        if msg is None:
            return None

        chat = msg["chat"]
        media_type, file_id, file_name = MediaType.NONE, None, None
        if msg.get("photo"):
            best = max(msg["photo"], key=lambda p: p.get("file_size") or p["width"] * p["height"])
            media_type, file_id, file_name = MediaType.PHOTO, best["file_id"], "photo.jpg"
        else:
            # order matters: GIFs arrive as both 'animation' and 'document'
            for key, mt in (("video", MediaType.VIDEO), ("animation", MediaType.ANIMATION),
                            ("document", MediaType.DOCUMENT), ("audio", MediaType.AUDIO),
                            ("voice", MediaType.VOICE)):
                if msg.get(key):
                    media_type, file_id, file_name = mt, msg[key]["file_id"], msg[key].get("file_name")
                    break
            else:
                if any(msg.get(k) for k in _UNSUPPORTED):
                    media_type = MediaType.UNSUPPORTED
        return IncomingMessage(
            platform=self.platform, chat_id=str(chat["id"]), chat_type=chat.get("type", ""),
            chat_username=chat.get("username", ""), message_id=str(msg["message_id"]),
            text=msg.get("text") or msg.get("caption") or "",
            media_type=media_type, media_file_id=file_id, media_file_name=file_name,
            media_group_id=msg.get("media_group_id"), is_edit=is_edit, raw=payload)

    def parse_callback(self, payload):
        cq = payload.get("callback_query")
        if not cq:
            return None
        m = cq.get("message") or {}
        return CallbackEvent(id=str(cq["id"]), data=cq.get("data") or "",
                             chat_id=str((m.get("chat") or {}).get("id", "")),
                             message_id=str(m.get("message_id", "")),
                             from_id=str((cq.get("from") or {}).get("id", "")))
