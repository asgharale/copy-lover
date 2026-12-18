from django.conf import settings

from platforms.base import PlatformClient
from platforms.registry import get_client

PLATFORMS = ("bale", "telegram")


def _token(platform: str) -> str:
    return {"bale": settings.BALE_BOT_TOKEN, "telegram": settings.TELEGRAM_BOT_TOKEN}.get(platform, "")


def control_client(platform: str) -> PlatformClient | None:
    token = _token(platform)
    return get_client(platform, token) if token else None


def configured_platforms() -> list[str]:
    return [p for p in PLATFORMS if _token(p)]
