import httpx
from ..base import NotSupportedError, PlatformClient, PlatformError, SentMessage

# VERIFY against the official Eitaayar docs. Based on third-party client libraries:
#   POST https://eitaayar.ir/api/<token>/sendMessage   (chat_id, text)
#   POST https://eitaayar.ir/api/<token>/sendFile      (chat_id, caption, file=multipart)
# where <token> looks like "bot12345:xxxxxxxx-xxxx-...".
BASE_URL = "https://eitaayar.ir/api"
_http = httpx.Client(timeout=120)


class EitaaClient(PlatformClient):
    can_receive = False   # Eitaayar has no way to receive channel messages
    can_edit = False

    def _call(self, method: str, data: dict | None = None, files: dict | None = None):
        url = f"{BASE_URL}/{self.token}/{method}"
        try:
            r = _http.post(url, data=data or {}, files=files)
            body = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise PlatformError(f"Eitaayar request failed ({type(e).__name__})") from None
        if not body.get("ok", False):
            msg = body.get("description") or body.get("message") or str(body)
            if "chat not found" in str(msg).lower():
                raise PlatformError("ایتایار کانال مقصد را پیدا نکرد. شناسهٔ مقصد در ایتایار و دسترسی انتشار ربات را بررسی کنید.", code=400)
            raise PlatformError(str(msg).replace(self.token, "[redacted]"),
                                code=r.status_code if r.status_code >= 400 else 400)
        return body.get("result") or {}

    def get_me(self):
        return self._call("getMe")

    def send_text(self, chat_id, text, buttons=None):
        res = self._call("sendMessage", {"chat_id": str(chat_id), "text": text})
        return SentMessage(str(res.get("message_id", "")))

    def send_media(self, chat_id, media_type, file, caption="", filename=None):
        if isinstance(file, str):
            raise NotSupportedError("Eitaa needs raw file bytes")
        if not filename:
            filename = {"photo": "photo.jpg", "video": "video.mp4", "animation": "animation.gif"}.get(media_type, "file")
        # Eitaayar classifies sendFile uploads from the multipart filename and
        # content type.  TemporaryFile objects may be left at EOF after logo
        # inspection, so always rewind before handing the stream to httpx.
        if hasattr(file, "seek"):
            file.seek(0)
        content_type = {"photo": "image/jpeg", "video": "video/mp4",
                        "animation": "image/gif"}.get(media_type, "application/octet-stream")
        if media_type == "document" and filename == "sticker.webm":
            content_type = "video/webm"
        elif media_type == "document" and filename == "sticker.tgs":
            content_type = "application/x-tgsticker"
        if media_type == "photo":
            # Public Eitaa stickers can be WebP or PNG despite the photo.jpg placeholder.
            if hasattr(file, "seek"):
                header = file.read(12)
                file.seek(0)
            else:
                header = file[:12]
            if header.startswith(b"RIFF") and header[8:] == b"WEBP":
                filename, content_type = "sticker.webp", "image/webp"
            elif header.startswith(b"\x89PNG\r\n\x1a\n"):
                filename, content_type = "photo.png", "image/png"
        # Eitaayar rejects WebP stickers with a nonempty caption.
        separate = bool(caption and filename.lower().endswith(".webp"))
        res = self._call("sendFile", {"chat_id": str(chat_id), "caption": "" if separate else caption},
                         files={"file": (filename, file, content_type)})
        if separate:
            try:
                self.send_text(chat_id, caption)
            except PlatformError as exc:
                # The sticker already arrived. Retrying would send it twice.
                raise PlatformError(f"استیکر ارسال شد ولی ارسال متن آن ناموفق بود: {exc}", code=400) from exc
        return SentMessage(str(res.get("message_id", "")), is_split=separate)
