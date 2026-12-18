from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from bots.models import Channel
from core.text import normalize
from routing.models import MessageLog
from . import dedup
from .embeddings import AITransientError
from .models import LineStat, MessageFingerprint


@shared_task(name="intelligence.record_manual", autoretry_for=(AITransientError,),
             retry_backoff=True, max_retries=3)
def record_manual(channel_id: int, message_id: str, text: str) -> None:
    """Remember what the admin posts by hand in a destination channel (for duplicate checks)."""
    channel = Channel.objects.filter(pk=channel_id).select_related("branding").first()
    if channel is None:
        return
    if MessageLog.objects.filter(rule__destination=channel, dest_message_id=message_id).exists():
        return       # our own post echoing back
    if MessageFingerprint.objects.filter(channel=channel, message_id=message_id).exists():
        return
    text = dedup.strip_own_signature(channel, text)
    if len(normalize(text)) < settings.DEDUP_MIN_CHARS:
        return
    dedup.store(channel, message_id, MessageFingerprint.Origin.MANUAL, dedup.fingerprint_text(text))


@shared_task(name="intelligence.prune")
def prune() -> None:
    from pipeline.models import AlbumItem
    now = timezone.now()
    MessageFingerprint.objects.filter(
        created_at__lt=now - timedelta(days=settings.FINGERPRINT_KEEP_DAYS)
    ).exclude(origin=MessageFingerprint.Origin.PENDING).delete()
    LineStat.objects.filter(count=1, verdict=LineStat.Verdict.UNKNOWN,
                            last_seen__lt=now - timedelta(days=14)).delete()
    AlbumItem.objects.filter(created_at__lt=now - timedelta(days=1)).delete()
