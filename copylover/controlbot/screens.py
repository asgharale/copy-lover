from bots.models import Bot, Channel
from intelligence.models import PendingShare
from routing.models import CopyRule

from .sections import MAIN_MENU, SECTIONS


def render_main(ctx, notice: str = "", new: bool = False) -> None:
    u = ctx.user
    pending = PendingShare.objects.filter(rule__owner=u, status=PendingShare.Status.PENDING).count()
    text = ((notice + "\n\n") if notice else "") + (
        f"🏠 منوی اصلی\n\n🤖 ربات‌ها: {Bot.objects.filter(owner=u).count()}\n"
        f"📢 کانال‌ها: {Channel.objects.filter(owner=u).count()}\n"
        f"🔁 قوانین فعال: {CopyRule.objects.filter(owner=u, is_active=True).count()}\n"
        f"🔔 در انتظار تأیید: {pending}")
    rows, row = [], []
    for key, label in MAIN_MENU:
        row.append((label + (f" ({pending})" if key == "pending" and pending else ""), f"s:{key}:list:0"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([("👤 حساب من", "acct")])
    ctx.show(text, rows, new=new)


def render_list(ctx, sec, page: int, arg, notice: str = "", new: bool = False) -> None:
    qs = sec.queryset(ctx.user, arg)
    total = qs.count()
    page = max(0, min(page, max(0, (total - 1) // sec.page_size)))
    items = list(qs[page * sec.page_size:(page + 1) * sec.page_size])
    suffix = f":{arg}" if arg else ""
    rows = list(sec.list_filters(arg))
    rows += [[(sec.label(o)[:60], f"s:{sec.key}:view:{o.pk}")] for o in items]
    nav = []
    if page > 0:
        nav.append(("◀", f"s:{sec.key}:list:{page - 1}{suffix}"))
    if (page + 1) * sec.page_size < total:
        nav.append(("▶", f"s:{sec.key}:list:{page + 1}{suffix}"))
    if nav:
        rows.append(nav)
    if sec.creatable:
        rows.append([("➕ جدید", f"s:{sec.key}:new{suffix}")])
    back = f"s:{sec.parent_section}:view:{arg}" if sec.parent_section and arg else "m"
    rows.append([("◀ بازگشت", back), ("🏠 منو", "m")])
    head = f"{sec.title}\n{total} مورد" if total else f"{sec.title}\nموردی وجود ندارد."
    ctx.show(((notice + "\n\n") if notice else "") + head, rows, new=new)


def render_view(ctx, sec, obj, notice: str = "", new: bool = False) -> None:
    k, pk = sec.key, obj.pk
    rows = []
    for field, label in sec.toggles.items():
        rows.append([(f"{'✅' if sec.get_value(obj, field) else '⬜'} {label}", f"s:{k}:tog:{pk}:{field}")])
    for field, step in sec.edit_steps.items():
        rows.append([(f"✏️ {step.label or field}", f"s:{k}:edit:{pk}:{field}")])
    for action, label in sec.actions.items():
        rows.append([(label, f"s:{k}:act:{pk}:{action}")])
    for child, label in sec.children:
        rows.append([(label, f"s:{child}:list:0:{pk}")])
    if sec.deletable:
        rows.append([("🗑 حذف", f"s:{k}:del:{pk}")])
    parent = sec.parent_id(obj)
    back = f"s:{k}:list:0:{parent}" if parent else f"s:{k}:list:0"
    rows.append([("◀ بازگشت", back), ("🏠 منو", "m")])
    ctx.show(((notice + "\n\n") if notice else "") + sec.detail(obj), rows, new=new)


def render_confirm_delete(ctx, sec, obj) -> None:
    warn = sec.delete_warning(obj)
    ctx.show(f"آیا از حذف «{sec.label(obj)}» مطمئن هستید؟" + (f"\n⚠️ {warn}" if warn else ""),
             [[("✅ بله، حذف شود", f"s:{sec.key}:delok:{obj.pk}"), ("✖ خیر", f"s:{sec.key}:view:{obj.pk}")]])


def render_account(ctx, notice: str = "") -> None:
    u = ctx.user
    linked = "، ".join(i.get_platform_display() for i in u.chat_identities.filter(verified_at__isnull=False))
    ctx.show(((notice + "\n\n") if notice else "") +
             f"👤 {u.get_full_name() or u.username}\nشماره: {u.phone or '—'}\nپیام‌رسان‌های متصل: {linked or '—'}\n\n"
             "برای تغییر شماره یا مشخصات، از «حساب من» در پنل وب استفاده کنید.",
             [[("🔓 خروج از این پیام‌رسان", "acct:out")], [("🏠 منو", "m")]])
