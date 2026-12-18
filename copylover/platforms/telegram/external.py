from django.conf import settings

from ..botapi import BotApiClient

_ALLOWED = ["message", "edited_message", "channel_post", "edited_channel_post", "callback_query"]


class TelegramClient(BotApiClient):
    api_base = settings.TELEGRAM_API_BASE.rstrip("/")

    @classmethod
    def client_kwargs(cls):
        kw = {"timeout": 60}
        if settings.TELEGRAM_PROXY:
            kw["proxy"] = settings.TELEGRAM_PROXY
        return kw

    def webhook_params(self, url):
        return {"url": url, "allowed_updates": _ALLOWED}

    def updates_params(self):
        return {"allowed_updates": _ALLOWED}