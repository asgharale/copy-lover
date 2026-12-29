import logging
import re
import secrets
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from bots.models import Bot, Channel, generate_link_code
from controlbot.auth import user_for
from intelligence import notify
from intelligence.models import MessageFingerprint, PendingShare
from intelligence.signatures import record_message
from intelligence.tasks import record_manual
from platforms.base import IncomingMessage, MediaType, PlatformError
from platforms.registry import get_client, get_client_class, get_parser
from routing.models import CopyRule, MessageLog

from .context import Awaiting, Context, Skip
from .models import AlbumItem
from .runner import analyze_text, format_for_destination
from .services import current_source, find_channel
from .steps import filters
from .steps import dedup as dedup_step
from .steps.publish import publish

logger = logging.getLogger(__name__)
RULE_RELATED = ("owner", "source__bot", "source__branding", "destination__bot", "destination__branding")
S = MessageLog.Status


def _set(log, status, **fields):
    log.status = status
    for k, v in fields.items():
        setattr(log, k, v)
    log.save(update_fields=["status", *fields, "updated_at"])


def _rule_ids(channel):
    return list(channel.outgoing_rules.filter(
        is_active=True, destination__bot__is_active=True,
        destination__source_mode=Channel.SourceMode.BOT).values_list("id", flat=True))


# ---------------------------------------------------------------- incoming --

@shared_task(name="pipeline.process_update")
def process_update(bot_id: int, payload: dict) -> None:
    bot = Bot.objects.filter(pk=bot_id, is_active=True).first()
    if bot is None or not get_client_class(bot.platform).can_receive:
        return
    parser = get_parser(bot.platform)

    cb = parser.parse_callback(payload)
    if cb is not None:
        _handle_callback(bot, cb)
        return
    msg = parser.parse(payload)
    if msg is None:
        return
    if msg.chat_type == "private":
        if not msg.is_edit and not _handle_bale_forward(bot, msg, payload.get("message") or {}):
            _handle_private(bot, msg)
        return

    channel = find_channel(bot, msg)
    if channel is None:
        return
    if msg.is_edit:
        for rid in _rule_ids(channel):
            edit_message.delay(rid, msg.to_dict())
        return
    queue_channel_message(channel, msg)


def _handle_bale_forward(bot, msg, raw) -> bool:
    origin = raw.get("forward_from_chat") or {}
    if bot.platform != "bale" or origin.get("type") != "channel":
        return False
    username = str(origin.get("username") or "").lstrip("@").lower()
    message_id = raw.get("forward_from_message_id")
    if not username or not message_id or not origin.get("id") or raw.get("has_protected_content"):
        return True
    sender = str((raw.get("from") or {}).get("id", ""))
    if not sender or sender != msg.chat_id:
        return True
    owner = bot.owner
    if not owner.is_staff or not owner.is_active:
        return True
    if bot.notify_chat_id != sender and user_for(bot.platform, sender) != owner:
        return True
    channel = Channel.objects.filter(bot=bot, source_mode=Channel.SourceMode.BALE_FORWARD,
                                     external_id__iexact=f"@{username}").first()
    if channel:
        msg.chat_id = str(origin["id"])
        msg.chat_type = "channel"
        msg.chat_username = username
        msg.message_id = str(message_id)
        msg.source_mode = Channel.SourceMode.BALE_FORWARD
        queue_channel_message(channel, msg)
    return True


def queue_channel_message(channel, msg):
    key = f"upd:{channel.pk}:{msg.message_id}"
    if not cache.add(key, 1, timeout=86400):
        return
    try:
        if (msg.source_mode == Channel.SourceMode.BOT and msg.text
                and channel.incoming_rules.filter(is_active=True).exists()):
            record_manual.apply_async(args=(channel.pk, msg.message_id, msg.text), countdown=10)
        if rule_ids := _rule_ids(channel):
            _queue_for_rules(channel, msg, rule_ids)
    except Exception:
        cache.delete(key)
        raise


def _queue_for_rules(channel, msg, rule_ids):
    if msg.media_group_id and not msg.album and msg.media_type in (MediaType.PHOTO, MediaType.VIDEO, MediaType.ANIMATION):
        AlbumItem.objects.get_or_create(channel=channel, group_id=msg.media_group_id,
                                        message_id=msg.message_id, defaults={"data": msg.to_dict()})
        key = f"album:{channel.pk}:{msg.media_group_id}"
        if cache.add(key, 1, timeout=60):
            try:
                finalize_album.apply_async(args=(channel.pk, msg.media_group_id),
                                           countdown=settings.ALBUM_WAIT_SECONDS)
            except Exception:
                cache.delete(key)
                raise
        return

    if msg.source_mode == Channel.SourceMode.BOT:
        record_message(channel, msg.text)
    data = msg.to_dict()
    for rid in rule_ids:
        analyze_message.delay(rid, data)


@shared_task(name="pipeline.finalize_album")
def finalize_album(channel_id: int, group_id: str) -> None:
    cache.delete(f"album:{channel_id}:{group_id}")
    rows = list(AlbumItem.objects.filter(channel_id=channel_id, group_id=group_id))
    channel = Channel.objects.filter(pk=channel_id).first()
    if not rows or channel is None:
        return
    rows.sort(key=lambda r: int(r.message_id) if r.message_id.isdigit() else 0)
    msgs = [IncomingMessage.from_dict(r.data) for r in rows]
    if channel.source_mode in Channel.AUTOMATIC_SOURCES:
        stamp = channel.watch_started_at.isoformat() if channel.watch_started_at else None
        msgs = [m for m in msgs if stamp is not None and m.watch_started_at == stamp]
        if not msgs:
            AlbumItem.objects.filter(pk__in=[r.pk for r in rows]).delete()
            return
    first = msgs[0]
    first.text = next((m.text for m in msgs if m.text), "")
    first.album = [{"media_type": str(m.media_type), "file_id": m.media_file_id,
                    "file_name": m.media_file_name} for m in msgs]
    if first.source_mode == Channel.SourceMode.BOT:
        record_message(channel, first.text)
    data = first.to_dict()
    for rid in _rule_ids(channel):
        analyze_message.delay(rid, data)
    AlbumItem.objects.filter(pk__in=[r.pk for r in rows]).delete()


def _handle_private(bot, msg) -> None:
    client = get_client(bot.platform, bot.token)
    text = (msg.text or "").strip()
    if text.startswith("/link"):
        key = f"linkfail:{bot.pk}:{msg.chat_id}"
        if cache.get(key, 0) >= 5:
            return
        code = text.split(maxsplit=1)[1].strip() if " " in text else ""
        if (code and bot.link_code and secrets.compare_digest(code.encode(), bot.link_code.encode())
                and Bot.objects.filter(pk=bot.pk, link_code=bot.link_code).update(
                    notify_chat_id=msg.chat_id, link_code=generate_link_code(), updated_at=timezone.now())):
            cache.delete(key)
            reply = "✅ این گفتگو برای دریافت اعلان‌ها ثبت شد."
        else:
            cache.set(key, cache.get(key, 0) + 1, 3600)
            reply = "کد نامعتبر است."
    else:
        reply = "برای دریافت اعلان‌ها، دستور /link و کد پیوند را (از پنل مدیریت) بفرستید."
    try:
        client.send_text(msg.chat_id, reply)
    except PlatformError:
        pass


def _handle_callback(bot, cb) -> None:
    client = get_client(bot.platform, bot.token)

    def answer(text=""):
        try:
            client.answer_callback(cb.id, text)
        except PlatformError:
            pass

    m = re.fullmatch(r"ps:(\d+):([ar])", cb.data or "")
    if not m:
        return answer()
    pending = PendingShare.objects.select_related("rule").filter(pk=int(m.group(1))).first()
    allowed = (pending and pending.notifier_bot_id == bot.pk
               and bot.notify_chat_id == cb.chat_id == cb.from_id
               and pending.notify_message_id == cb.message_id and pending.rule.owner_id == bot.owner_id)
    if not allowed:
        return answer("دسترسی ندارید")
    approve = m.group(2) == "a"
    done = resolve_pending(pending.pk, approve, bot.platform)
    answer(("تأیید شد ✅" if approve else "رد شد ❌") if done else "قبلاً تصمیم‌گیری شده")


# ----------------------------------------------------------------- analysis -

@shared_task(bind=True, name="pipeline.analyze_message", max_retries=4)
def analyze_message(self, rule_id: int, msg_data: dict, force: bool = False) -> None:
    rule = CopyRule.objects.select_related(*RULE_RELATED).filter(pk=rule_id).first()
    if rule is None or not rule.is_active:
        return
    msg = IncomingMessage.from_dict(msg_data)
    if not current_source(rule, msg):
        return
    if MessageLog.objects.filter(rule__destination=rule.source, dest_message_id=msg.message_id).exists():
        return                                          # our own post echoing back: avoid loops

    log, created = MessageLog.objects.get_or_create(
        rule=rule, source_message_id=msg.message_id,
        defaults={"status": S.PENDING, "preview": (msg.text or "")[:400], "source_mode": msg.source_mode})
    if not created:
        stale = log.status == S.PENDING and log.updated_at < timezone.now() - timedelta(minutes=10)
        retrying = log.status == S.PENDING and self.request.retries > 0
        resumed = log.status == S.AWAITING and force
        if not (stale or retrying or resumed or log.status == S.FAILED):
            return                                      # already handled
        _set(log, S.PENDING, error="", source_mode=msg.source_mode)

    ctx = Context(rule, msg, force=force)
    fp_id = None
    try:
        filters.run(ctx)
        analyze_text(ctx)
        if msg.source_mode == Channel.SourceMode.BOT:
            fp_id = dedup_step.run(ctx)
    except Skip as s:
        review = None
        if s.reason.startswith("ad_"):
            review = {"message": msg.to_dict(), "source": rule.source_id, "destination": rule.destination_id,
                      "chat": rule.destination.external_id, "bot": rule.destination.bot_id}
        _set(log, S.SKIPPED, skip_reason=s.reason[:100], removed_lines=ctx.removed, review_data=review)
        return
    except Awaiting as a:
        _set(log, S.AWAITING, skip_reason="duplicate_pending", removed_lines=ctx.removed)
        _notify(a.pending_id)
        return
    except Exception as e:
        _set(log, S.FAILED, error=repr(e))
        raise

    if ctx.fp_failed and self.request.retries < self.max_retries:
        # embedding service unreachable: try again later; after the last retry we publish without the checks
        raise self.retry(countdown=min(600, 30 * 2 ** self.request.retries))

    log.removed_lines = ctx.removed
    log.save(update_fields=["removed_lines", "updated_at"])
    publish_message.delay(log.pk, msg_data, ctx.text, fp_id)


def _notify(pending_id: int) -> None:
    try:
        with transaction.atomic():
            pending = PendingShare.objects.select_for_update(of=("self",)).select_related(
                "rule__owner", "rule__source", "rule__destination__bot",
            ).filter(pk=pending_id, status=PendingShare.Status.PENDING).first()
            if pending:
                notify.send_notification(pending)
    except Exception:
        logger.exception("notification crashed for pending %s", pending_id)


# --------------------------------------------------------------- publishing -

def _drop_fp(fp_id):
    if fp_id:
        MessageFingerprint.objects.filter(pk=fp_id).delete()


@shared_task(bind=True, name="pipeline.publish_message", max_retries=5)
def publish_message(self, log_id: int, msg_data: dict, text: str, fp_id: int | None = None) -> None:
    log = MessageLog.objects.select_related(
        *(f"rule__{relation}" for relation in RULE_RELATED)
    ).filter(pk=log_id).first()
    if log is None or log.status == S.COPIED:
        return
    if not log.rule.is_active or not log.rule.destination.bot.is_active:
        _set(log, S.SKIPPED, skip_reason="inactive_rule_or_bot")
        _drop_fp(fp_id)
        return
    if not log.rule.destination.destination_is_open():
        _set(log, S.SKIPPED, skip_reason="destination_paused")
        _drop_fp(fp_id)
        return
    msg = IncomingMessage.from_dict(msg_data)
    if not current_source(log.rule, msg):
        _set(log, S.SKIPPED, skip_reason="source_mode_changed")
        _drop_fp(fp_id)
        return
    ctx = Context(log.rule, msg)
    ctx.text = text
    try:
        format_for_destination(ctx)
        result = publish(ctx)
    except Skip as e:
        _set(log, S.SKIPPED, skip_reason=e.reason, error="", logo_matches=ctx.logo_matches)
        _drop_fp(fp_id)
        return
    except PlatformError as e:
        _set(log, S.FAILED, error=str(e))
        if e.is_transient and self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=e.retry_after or min(300, 5 * 2 ** self.request.retries))
        logger.warning("rule %s msg %s failed: %s", log.rule_id, log.source_message_id, e)
        _drop_fp(fp_id)
        return
    except Exception as e:
        _set(log, S.FAILED, error=repr(e))
        _drop_fp(fp_id)
        raise

    _set(log, S.COPIED, dest_message_id=result.message_id,
         has_media=result.has_media, is_split=result.is_split,
         logo_matches=ctx.logo_matches, skip_reason="", error="")
    if fp_id:
        try:
            with transaction.atomic():
                MessageFingerprint.objects.filter(pk=fp_id).update(
                    origin=MessageFingerprint.Origin.PUBLISHED, message_id=result.message_id)
        except IntegrityError:
            _drop_fp(fp_id)


@shared_task(name="pipeline.edit_message")
def edit_message(rule_id: int, msg_data: dict) -> None:
    rule = CopyRule.objects.select_related(*RULE_RELATED).filter(pk=rule_id).first()
    if rule is None or not rule.is_active or not rule.sync_edits:
        return
    if not rule.destination.destination_is_open():
        return
    msg = IncomingMessage.from_dict(msg_data)
    log = MessageLog.objects.filter(rule=rule, source_message_id=msg.message_id, status=S.COPIED).first()
    if msg.source_mode != rule.source.source_mode or log is None or log.is_split or not log.dest_message_id:
        return
    dst = rule.destination
    client = get_client(dst.bot.platform, dst.bot.token)
    if not client.can_edit:
        return
    ctx = Context(rule, msg)
    try:
        analyze_text(ctx)
        format_for_destination(ctx)
    except Skip:
        return
    try:
        if log.has_media:
            client.edit_caption(dst.external_id, log.dest_message_id, ctx.text)
        else:
            client.edit_text(dst.external_id, log.dest_message_id, ctx.text)
    except PlatformError as e:
        logger.info("edit sync skipped for rule %s msg %s: %s", rule_id, msg.message_id, e)


# ------------------------------------------------------- admin decisions ----

@shared_task(name="pipeline.resolve_pending")
def resolve_pending(pending_id: int, approve: bool | None, via: str = "panel") -> bool:
    """approve True/False = admin decision, None = expired."""
    P = PendingShare.Status
    with transaction.atomic():
        p = PendingShare.objects.select_for_update().filter(pk=pending_id, status=P.PENDING).first()
        if p is None:
            return False
        p.status = P.EXPIRED if approve is None else P.APPROVED if approve else P.REJECTED
        p.decided_at, p.decided_via = timezone.now(), via
        p.save(update_fields=["status", "decided_at", "decided_via", "updated_at"])

        if approve:
            analyze_message.delay(p.rule_id, p.msg_data, True)
        else:
            reason = "rejected_by_admin" if approve is False else "pending_expired"
            MessageLog.objects.filter(rule_id=p.rule_id, source_message_id=p.source_message_id
                                      ).update(status=S.SKIPPED, skip_reason=reason, updated_at=timezone.now())
            if p.fingerprint_id:
                MessageFingerprint.objects.filter(pk=p.fingerprint_id).delete()
    label = "⌛ منقضی شد" if approve is None else "✅ تأیید شد" if approve else "❌ رد شد"
    notify.finish_notification(p, label)
    return True


@shared_task(name="pipeline.expire_pending")
def expire_pending() -> None:
    cutoff = timezone.now() - timedelta(hours=settings.PENDING_EXPIRE_HOURS)
    for pk in PendingShare.objects.filter(
            status=PendingShare.Status.PENDING, created_at__lt=cutoff).values_list("pk", flat=True):
        resolve_pending(pk, None, "expired")
