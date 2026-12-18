import logging
import re

from accounts.models import ChatIdentity
from django.core.exceptions import ValidationError
from core.locks import dest_lock
from intelligence.models import PendingShare
from platforms.base import PlatformError
from platforms.registry import get_parser

from . import auth, flows, screens
from .clients import control_client
from .models import ConversationState
from .framework import errors
from .sections import SECTIONS
from .ui import Ctx

log = logging.getLogger(__name__)
HELP = "دستورها:\n/menu منوی اصلی\n/cancel لغو عملیات جاری"
LOGIN_KEYBOARD = {"keyboard": [[{"text": "📱 ارسال شماره من", "request_contact": True}]],
                  "resize_keyboard": True, "one_time_keyboard": True}


def handle_update(platform: str, payload: dict) -> None:
    client = control_client(platform)
    if client is None:
        return
    cb = get_parser(platform).parse_callback(payload)
    msg = payload.get("message")
    if cb is not None:
        chat_id = cb.chat_id
        if not chat_id or cb.from_id != chat_id:
            return
    elif msg and (msg.get("chat") or {}).get("type") == "private":
        chat_id = str(msg["chat"]["id"])
    else:
        return                                   # control bots talk in private chats only
    with dest_lock(f"ctl:{platform}:{chat_id}"):     # one update at a time per chat
        if cb is not None:
            _on_callback(platform, client, cb)
        else:
            _on_message(platform, client, msg)


def _ctx(platform, client, user, chat_id, msg_id=None) -> Ctx:
    state, _ = ConversationState.objects.get_or_create(platform=platform, chat_id=chat_id)
    return Ctx(platform, client, user, chat_id, state, msg_id)


def _ask_login(client, chat_id, notice: str = "") -> None:
    text = ((notice + "\n\n") if notice else "") + (
        "برای ورود، شماره موبایل خود را با دکمه‌ی زیر بفرستید. "
        "این شماره باید توسط مدیر سامانه برای حساب شما ثبت شده باشد.")
    client.send_with_markup(chat_id, text, LOGIN_KEYBOARD)


def _on_message(platform, client, m: dict) -> None:
    sender = m.get("from") or {}
    uid = str(sender.get("id", ""))
    chat_id = str(m["chat"]["id"])
    if uid != chat_id:
        return
    user = auth.user_for(platform, uid)

    if user is None:
        contact = m.get("contact")
        if not contact:
            return _ask_login(client, chat_id)
        user, reply = auth.verify_contact(platform, sender, chat_id, contact)
        if user is None:
            return _ask_login(client, chat_id, reply)
        client.send_with_markup(chat_id, f"✅ خوش آمدید {user.get_full_name() or user.username}",
                                {"remove_keyboard": True})
        return screens.render_main(_ctx(platform, client, user, chat_id), new=True)

    ctx = _ctx(platform, client, user, chat_id)
    text = (m.get("text") or "").strip()
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        if cmd == "/cancel":
            flows.cancel(ctx, new=True)
        elif cmd == "/help":
            client.send_text(chat_id, HELP)
        else:
            flows.clear(ctx)
            screens.render_main(ctx, new=True)
        return
    if ctx.state.flow:
        return flows.feed(ctx, m)
    screens.render_main(ctx, new=True)


def _on_callback(platform, client, cb) -> None:
    try:
        client.answer_callback(cb.id)
    except PlatformError:
        pass
    user = auth.user_for(platform, cb.from_id)
    if user is None:
        return _ask_login(client, cb.chat_id, "نشست شما معتبر نیست.")
    ctx = _ctx(platform, client, user, cb.chat_id, cb.message_id)
    data = cb.data or ""

    if data == "m":
        flows.clear(ctx)
        return screens.render_main(ctx)
    if data == "acct":
        return screens.render_account(ctx)
    if data == "acct:out":
        ChatIdentity.objects.filter(user=user, platform=platform).update(verified_at=None)
        flows.clear(ctx)
        client.send_with_markup(cb.chat_id, "از این پیام‌رسان خارج شدید. برای ورود دوباره شماره‌تان را بفرستید.",
                                LOGIN_KEYBOARD)
        return
    if data.startswith("f:"):
        return flows.on_callback(ctx, data)
    if data.startswith("ps:"):
        return _on_pending(ctx, data)
    if data.startswith("s:"):
        return _on_section(ctx, data.split(":"))
    screens.render_main(ctx)


def _on_pending(ctx, data: str) -> None:
    """Approve/reject buttons on the duplicate-news notification message itself."""
    from pipeline.tasks import resolve_pending
    m = re.fullmatch(r"ps:(\d+):([ar])", data)
    p = PendingShare.objects.filter(pk=int(m.group(1)), rule__owner=ctx.user).first() if m else None
    if p is None:
        return
    resolve_pending(p.pk, m.group(2) == "a", ctx.platform)     # also edits the notification message


def _on_section(ctx, parts: list) -> None:
    sec = SECTIONS.get(parts[1]) if len(parts) > 2 else None
    if sec is None:
        return screens.render_main(ctx)
    verb, rest = parts[2], parts[3:]

    if verb == "list":
        page = int(rest[0]) if rest and rest[0].isdigit() else 0
        return screens.render_list(ctx, sec, page, rest[1] if len(rest) > 1 else None)
    if verb == "new":
        if not sec.creatable:
            return screens.render_main(ctx)
        return flows.start_create(ctx, sec, rest[0] if rest else None)

    obj = sec.scope(ctx.user).filter(pk=rest[0]).first() if rest and rest[0].isdigit() else None
    if obj is None:
        return screens.render_list(ctx, sec, 0, None, notice="⚠️ مورد یافت نشد.")

    if verb == "view":
        return screens.render_view(ctx, sec, obj)
    if verb == "edit" and len(rest) > 1 and rest[1] in sec.edit_steps:
        return flows.start_edit(ctx, sec, obj, rest[1])
    if verb == "tog" and len(rest) > 1 and rest[1] in sec.toggles:
        try:
            sec.set_value(obj, rest[1], not bool(sec.get_value(obj, rest[1])), ctx)
        except ValidationError as e:
            obj.refresh_from_db()
            return screens.render_view(ctx, sec, obj, notice=f"⚠️ {errors(e)}")
        return screens.render_view(ctx, sec, sec.scope(ctx.user).get(pk=obj.pk))
    if verb == "act" and len(rest) > 1 and rest[1] in sec.actions:
        notice = sec.run_action(ctx, obj, rest[1])
        fresh = sec.scope(ctx.user).filter(pk=obj.pk).first()
        if fresh is None:                      # e.g. a pending item that was just decided
            return screens.render_list(ctx, sec, 0, None, notice=notice)
        return screens.render_view(ctx, sec, fresh, notice)
    if verb == "del" and sec.deletable:
        return screens.render_confirm_delete(ctx, sec, obj)
    if verb == "delok" and sec.deletable:
        parent = sec.parent_id(obj)
        obj.delete()
        return screens.render_list(ctx, sec, 0, parent, notice="🗑 حذف شد.")
    screens.render_view(ctx, sec, obj)
