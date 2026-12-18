from celery import shared_task

from . import router


@shared_task(name="controlbot.handle_update")
def handle_update(platform: str, payload: dict) -> None:
    router.handle_update(platform, payload)
