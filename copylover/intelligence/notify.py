import logging

from controlbot.clients import control_client
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class

log = logging.getLogger(__name__)


def snippet(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[:n].rstrip() + "…"


def _message(pending):
    rule = pending.rule
    text = (
        "🔔 خبر تکراری احتمالی\n\n"
        f"کانال مقصد: {rule.destination.title}\n"
        f"منبع: {rule.source.title}\n"
        f"شباهت: {round(pending.similarity * 100)}٪\n"
        f"تعداد کانال‌های مشابه دیگر: {pending.similar_count}\n\n"
        f"📩 پیام جدید:\n{snippet(pending.final_text, 350)}\n\n"
        f"📌 پیام مشابه قبلی:\n{snippet(pending.match_text, 250)}\n\n"
        "منتشر شود؟")
    buttons = [[("✅ منتشر کن", f"ps:{pending.pk}:a"), ("❌ رد کن", f"ps:{pending.pk}:r")]]
    return text, buttons


def pick_notifier(owner, prefer_bot):
    """Legacy: a customer's own bot linked with /link."""
    for bot in [prefer_bot, *owner.bots.filter(is_active=True).exclude(pk=prefer_bot.pk)]:
        cls = get_client_class(bot.platform)
        if bot.is_active and bot.notify_chat_id and cls.can_receive and cls.can_send:
            return bot
    return None


def send_notification(pending) -> bool:
    if not pending.rule.owner.is_active or not pending.rule.owner.is_staff:
        return False
    if pending.notifications or pending.notify_message_id:
        return True
    text, buttons = _message(pending)
    sent = []
    for ident in pending.rule.owner.chat_identities.filter(verified_at__isnull=False):
        client = control_client(ident.platform)
        if client is None:
            continue
        try:
            m = client.send_text(ident.chat_id, text, buttons=buttons)
        except PlatformError as e:
            log.warning("control notification failed for pending %s on %s: %s", pending.pk, ident.platform, e)
            continue
        sent.append({"platform": ident.platform, "chat_id": ident.chat_id, "message_id": m.message_id})
    if sent:
        type(pending).objects.filter(pk=pending.pk).update(notifications=sent)
        return True

    bot = pick_notifier(pending.rule.owner, pending.rule.destination.bot)      # fallback
    if bot is None:
        log.info("no verified chat for owner %s; pending %s waits in the panel", pending.rule.owner_id, pending.pk)
        return False
    try:
        m = get_client(bot.platform, bot.token).send_text(bot.notify_chat_id, text, buttons=buttons)
    except PlatformError as e:
        log.warning("legacy notification failed for pending %s: %s", pending.pk, e)
        return False
    type(pending).objects.filter(pk=pending.pk).update(notifier_bot=bot, notify_message_id=m.message_id)
    return True


def finish_notification(pending, label: str) -> None:
    text = f"{label}\n\n{snippet(pending.final_text, 300)}"
    for n in pending.notifications or []:
        client = control_client(n["platform"])
        if client:
            try:
                client.edit_text(n["chat_id"], n["message_id"], text)
            except PlatformError:
                pass
    bot = pending.notifier_bot
    if bot and pending.notify_message_id:
        try:
            get_client(bot.platform, bot.token).edit_text(bot.notify_chat_id, pending.notify_message_id, text)
        except PlatformError:
            pass
