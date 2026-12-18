import math

from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.text import normalize
from platforms.base import PlatformError

from . import screens
from .framework import errors
from .sections import SECTIONS


def _save(ctx):
    ctx.state.save(update_fields=["flow", "updated_at"])


def clear(ctx):
    if ctx.state.flow:
        ctx.state.flow = {}
        _save(ctx)


def cancel(ctx, notice: str = "✖ لغو شد.", new: bool = False):
    clear(ctx)
    screens.render_main(ctx, notice=notice, new=new)


def _steps(sec, flow):
    return sec.create_steps if flow["kind"] == "create" else [sec.edit_steps[flow["field"]]]


def start_create(ctx, sec, arg):
    ctx.state.flow = {"kind": "create", "section": sec.key, "arg": arg, "obj": None, "field": None,
                      "i": 0, "values": {}}
    _save(ctx)
    ask(ctx, sec)


def start_edit(ctx, sec, obj, field):
    ctx.state.flow = {"kind": "edit", "section": sec.key, "arg": sec.parent_id(obj), "obj": obj.pk, "field": field,
                      "i": 0, "values": {}}
    _save(ctx)
    ask(ctx, sec)


def ask(ctx, sec, notice: str = "", new: bool = False):
    flow = ctx.state.flow
    step = _steps(sec, flow)[flow["i"]]
    buttons = []
    if step.kind == "choice":
        options = step.options(ctx.user, flow["values"], flow["arg"])
        if not options and not step.optional:
            return cancel(ctx, "⚠️ گزینه‌ای برای انتخاب وجود ندارد؛ ابتدا مورد لازم را بسازید.", new=new)
        buttons += [[(label, f"f:p:{value}")] for value, label in options]
    tail = []
    if step.optional and step.kind != "image":
        tail.append(("⏭ رد کردن", "f:skip"))
    tail.append(("✖ انصراف", "f:cancel"))
    buttons.append(tail)
    hint = "\n(برای پاک کردن مقدار «-» بفرستید)" if step.optional and flow["kind"] == "edit" else ""
    ctx.show(((notice + "\n\n") if notice else "") + step.prompt + hint, buttons, new=new)


def _number(text: str, kind: str):
    t = normalize(text).replace("٫", ".").replace(",", ".").replace("%", "").replace("٪", "").strip()
    v = float(t)
    if not math.isfinite(v) or (kind == "int" and not v.is_integer()):
        raise ValueError("invalid number")
    return int(v) if kind == "int" else v


def _accept(ctx, sec, step, value, new: bool = False):
    flow = ctx.state.flow
    try:
        if value is not None and step.parse:
            value = step.parse(value, ctx.user, flow["values"])
    except ValueError as e:
        return ask(ctx, sec, notice=f"⚠️ {e}", new=new)
    flow["values"][step.name] = value
    flow["i"] += 1
    if flow["i"] < len(_steps(sec, flow)):
        _save(ctx)
        return ask(ctx, sec, new=new)
    return _finish(ctx, sec, new)


def _finish(ctx, sec, new: bool):
    flow = ctx.state.flow
    ctx.state.flow = {}                    # cleared first so a secret never stays stored
    _save(ctx)
    arg = flow["arg"]
    try:
        if flow["kind"] == "create":
            obj, notice = sec.create(ctx.user, flow["values"], arg), "✅ ایجاد شد."
        else:
            obj = sec.scope(ctx.user).filter(pk=flow["obj"]).first()
            if obj is None:
                return screens.render_main(ctx, "⚠️ مورد یافت نشد.", new=new)
            sec.set_value(obj, flow["field"], flow["values"][flow["field"]], ctx)
            obj, notice = sec.scope(ctx.user).get(pk=obj.pk), "✅ ذخیره شد."
    except (ValueError, PlatformError, ValidationError) as e:
        return screens.render_list(ctx, sec, 0, arg, notice=f"⚠️ {errors(e)}", new=new)
    except IntegrityError:
        return screens.render_list(ctx, sec, 0, arg, notice="⚠️ این مقدار با مورد دیگری تداخل دارد.", new=new)
    screens.render_view(ctx, sec, obj, notice, new=new)


def on_callback(ctx, data: str):
    flow = ctx.state.flow
    if data == "f:cancel":
        return cancel(ctx)
    sec = SECTIONS.get(flow.get("section")) if flow else None
    if sec is None:
        return screens.render_main(ctx, "⚠️ این منو منقضی شده است.")
    step = _steps(sec, flow)[flow["i"]]
    if data == "f:skip" and step.optional and step.kind != "image":
        return _accept(ctx, sec, step, None)
    if data.startswith("f:p:") and step.kind == "choice":
        value = data[4:]
        if value in {v for v, _ in step.options(ctx.user, flow["values"], flow["arg"])}:
            return _accept(ctx, sec, step, value)
    ask(ctx, sec)


def feed(ctx, m: dict):
    """A typed message or photo while a wizard is active."""
    flow = ctx.state.flow
    sec = SECTIONS.get(flow.get("section"))
    if sec is None:
        return cancel(ctx, new=True)
    step = _steps(sec, flow)[flow["i"]]
    if step.secret:
        try:
            ctx.client.delete_message(ctx.chat_id, m["message_id"])
        except PlatformError:
            pass
    text = (m.get("text") or "").strip()
    if step.kind == "choice":
        return ask(ctx, sec, "⚠️ از دکمه‌ها انتخاب کنید.", new=True)
    if step.kind == "image":
        if step.optional and text == "-":
            return _accept(ctx, sec, step, None, new=True)
        if photos := m.get("photo"):
            best = max(photos, key=lambda p: p.get("file_size") or p.get("width", 0) * p.get("height", 0))
            return _accept(ctx, sec, step, best["file_id"], new=True)
        if document := m.get("document"):
            return _accept(ctx, sec, step, document["file_id"], new=True)
        return ask(ctx, sec, "⚠️ لطفاً یک عکس یا فایل تصویر بفرستید.", new=True)
    if not text:
        return ask(ctx, sec, "⚠️ لطفاً متن بفرستید.", new=True)
    if step.optional and text == "-":
        return _accept(ctx, sec, step, None, new=True)
    if step.kind in ("int", "float"):
        try:
            value = _number(text, step.kind)
        except ValueError:
            return ask(ctx, sec, "⚠️ یک عدد معتبر بفرستید.", new=True)
        if (step.min is not None and value < step.min) or (step.max is not None and value > step.max):
            return ask(ctx, sec, f"⚠️ عدد باید بین {step.min:g} و {step.max:g} باشد.", new=True)
        return _accept(ctx, sec, step, value, new=True)
    return _accept(ctx, sec, step, text, new=True)
