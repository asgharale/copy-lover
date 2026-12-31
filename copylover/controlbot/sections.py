from io import BytesIO

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError

from bots.models import Bot, Branding, Channel, Platform, normalize_external_id
from bots.public_sources import validate_preview
from intelligence.models import AdExample, ChannelKeyword, LineStat, PendingShare
from platforms.base import PlatformError
from platforms.registry import get_client, get_client_class
from routing.models import AdKeyword, CopyRule, MessageLog, SignaturePattern

from .framework import Section, Step, errors, snippet

ON, OFF = "🟢", "🔴"


# ---- step helpers ----------------------------------------------------------

def _own_bots(user, values, arg):
    return [(b.pk, f"{b.name} ({b.get_platform_display()})") for b in Bot.objects.filter(owner=user)]


def _channels(user, exclude=None, receivers_only=False, destinations_only=False):
    out = []
    for c in Channel.objects.filter(owner=user).select_related("bot").exclude(pk=exclude):
        if (receivers_only and c.source_mode == Channel.SourceMode.BOT
                and not get_client_class(c.bot.platform).can_receive):
            continue
        if destinations_only and c.source_mode != Channel.SourceMode.BOT:
            continue
        out.append((c.pk, f"{c.title} [{c.bot.get_platform_display()}]"))
    return out


def _source_channels(user, values, arg):
    return _channels(user, receivers_only=True)


def _dest_channels(user, values, arg):
    return _channels(user, exclude=values.get("source"), destinations_only=True)


def _any_channel(user, values, arg):
    return _channels(user)


def _check_token(value, user, values):
    value = value.strip()
    try:
        info = get_client(values["platform"], value).get_me()
    except PlatformError:
        raise ValueError("توکن نامعتبر است یا پلتفرم پاسخ نداد.")
    values["username"] = (info or {}).get("username", "") or ""
    return value


def _ext_id(value, user, values):
    v = normalize_external_id(value)
    if not v:
        raise ValueError("شناسه معتبر نیست.")
    return v


def _threshold(value, user, values):
    v = value / 100 if value > 1 else value
    if not 0.5 <= v <= 1.0:
        raise ValueError("عددی بین ۵۰ و ۱۰۰ (درصد) بفرستید.")
    return v


# ---- sections --------------------------------------------------------------

class BotsSection(Section):
    key, title = "bots", "🤖 ربات‌ها"
    toggles = {"is_active": "فعال"}
    actions = {"test": "🔌 تست اتصال", "hook": "🌐 ثبت وب‌هوک", "unhook": "⛔ حذف وب‌هوک"}
    create_steps = [
        Step("platform", "ربات مربوط به کدام پیام‌رسان است؟", "choice", choices=list(Platform.choices)),
        Step("name", "یک نام برای این ربات بنویسید:"),
        Step("token", "توکن ربات را بفرستید. پیام شما پس از خواندن پاک می‌شود:", secret=True, parse=_check_token),
    ]
    edit_steps = {
        "name": Step("name", "نام جدید ربات:", label="نام"),
        "token": Step("token", "توکن جدید را بفرستید. پیام شما پس از خواندن پاک می‌شود:", secret=True, label="توکن"),
    }

    def scope(self, user):
        return Bot.objects.filter(owner=user).order_by("name", "id")

    def label(self, o):
        return f"{ON if o.is_active else OFF} {o.name} ({o.get_platform_display()})"

    def detail(self, o):
        return (f"🤖 {o.name}\nپلتفرم: {o.get_platform_display()}\nنام کاربری: @{o.username or '—'}\n"
                f"کانال‌ها: {o.channels.count()}")

    def delete_warning(self, o):
        return "کانال‌ها و قوانین وابسته به این ربات هم حذف می‌شوند."

    def create(self, user, values, arg):
        bot = Bot(owner=user, platform=values["platform"], name=values["name"],
                  token=values["token"], username=values.get("username", ""))
        bot.full_clean()
        bot.save()
        return bot

    def set_value(self, obj, field, value, ctx):
        if field == "token":
            details = {"platform": obj.platform}
            value = _check_token(value, ctx.user, details)
            obj.username = details["username"]
        super().set_value(obj, field, value, ctx)

    def run_action(self, ctx, obj, action):
        client = get_client(obj.platform, obj.token)
        try:
            if action == "test":
                return f"✅ اتصال برقرار است (@{(client.get_me() or {}).get('username', '')})"
            if action == "hook":
                if not get_client_class(obj.platform).can_receive:
                    return "⚠️ این پلتفرم امکان دریافت پیام ندارد."
                if not settings.PUBLIC_BASE_URL:
                    return "⚠️ PUBLIC_BASE_URL تنظیم نشده است."
                client.set_webhook(obj.webhook_url)
                return "✅ وب‌هوک ثبت شد."
            if action == "unhook":
                client.delete_webhook()
                return "✅ وب‌هوک حذف شد."
        except PlatformError as e:
            return f"❌ {e}"
        return ""


class ChannelsSection(Section):
    key, title = "channels", "📢 کانال‌ها"
    toggles = {"apply_logo": "درج لوگو روی تصاویر", "watching": "پایش عمومی"}
    actions = {"sync": "🔄 دریافت اطلاعات از پیام‌رسان"}
    children = [("kw", "🔑 کلمات کلیدی"), ("sp", "✂️ الگوهای امضا"), ("ls", "🧾 خطوط پرتکرار")]
    create_steps = [
        Step("bot", "این کانال با کدام ربات مدیریت می‌شود؟ (ربات باید در کانال ادمین باشد)", "choice",
             choices=_own_bots),
        Step("external_id", "شناسه کانال را بفرستید (عدد یا @username یا لینک):", parse=_ext_id),
        Step("title", "عنوان کانال (یا رد کنید تا از پیام‌رسان گرفته شود):", optional=True),
    ]
    edit_steps = {
        "title": Step("title", "عنوان جدید کانال:", label="عنوان"),
        "topic": Step("topic", "موضوع کانال، مثلاً «اخبار ورزشی»:", optional=True, label="موضوع"),
        "signature": Step("signature", "متن امضای این کانال (زیر هر پیام اضافه می‌شود):", optional=True,
                          label="امضا"),
        **{
            field: Step(field, f"لوگوی {slot} را به‌صورت عکس یا فایل تصویر بفرستید. برای حذف «-» بفرستید.",
                        kind="image", optional=True, label=f"لوگوی {slot}")
            for slot, field in enumerate(Branding.LOGO_FIELDS, start=1)
        },
        "logo_position": Step("logo_position", "جای لوگو روی عکس:", kind="choice",
                              choices=Branding.LogoPosition.choices, label="جای لوگو"),
        "external_id": Step("external_id", "شناسه جدید (عدد یا @username):", parse=_ext_id, label="شناسه"),
        "source_mode": Step("source_mode", "روش دریافت پیام از این کانال:", kind="choice",
                            choices=Channel.SourceMode.choices, label="روش دریافت"),
    }

    def scope(self, user):
        return Channel.objects.filter(owner=user).select_related("bot").order_by("title", "id")

    def label(self, o):
        return f"{o.title} [{o.bot.get_platform_display()}]"

    @staticmethod
    def _branding(ch):
        return Branding.objects.get_or_create(channel=ch)[0]

    def detail(self, o):
        b = getattr(o, "branding", None)
        sig = (b.signature.strip() if b else "") or "—"
        slots = "، ".join(str(slot) for slot, _ in b.logo_references()) if b else ""
        return (f"📢 {o.title}\nپلتفرم: {o.bot.get_platform_display()} ({o.bot.name})\nشناسه: {o.external_id}\n"
                f"روش دریافت: {o.get_source_mode_display()}\n"
                f"موضوع: {o.topic or '—'}\nشمارهٔ لوگوهای ثبت‌شده: {slots or '—'}\nامضا:\n{sig}")

    def get_value(self, obj, field):
        if field == "watching":
            return obj.watch_started_at is not None
        return getattr(self._branding(obj), field) if field == "apply_logo" else getattr(obj, field)

    def set_value(self, obj, field, value, ctx):
        if field == "watching":
            if obj.source_mode not in Channel.AUTOMATIC_SOURCES:
                raise ValidationError("ابتدا یکی از روش‌های پایش عمومی را انتخاب کنید.")
            if value:
                validate_preview(obj.source_mode, obj.external_id)
            obj.set_watching(value)
        elif field in ("source_mode", "external_id"):
            mode = value if field == "source_mode" else obj.source_mode
            handle = value if field == "external_id" else obj.external_id
            validate_preview(mode, handle)
            obj.watch_warning = ""
            super().set_value(obj, field, value, ctx)
        elif field == "apply_logo":
            b = self._branding(obj)
            b.apply_logo = bool(value)
            b.save()
        elif field == "signature":
            b = self._branding(obj)
            b.signature = value or ""
            b.save()
        elif field == "logo_position":
            b = self._branding(obj)
            b.logo_position = value
            b.save(update_fields=["logo_position", "updated_at"])
        elif field in Branding.LOGO_FIELDS:
            if value is not None:
                data = ctx.client.download_file(value)
                try:
                    with Image.open(BytesIO(data)) as image:
                        extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}.get(image.format)
                        image.verify()
                except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
                    raise ValueError("فایل تصویر نامعتبر است.") from None
                if extension is None:
                    raise ValueError("تصویر باید JPEG، PNG یا WebP باشد.")
            b = self._branding(obj)
            if value is None:
                setattr(b, field, "")
            else:
                getattr(b, field).save(f"channel_{obj.pk}_{field}.{extension}", ContentFile(data), save=False)
            b.save(update_fields=[field, "updated_at"])
        else:
            super().set_value(obj, field, value, ctx)

    def _sync(self, ch, overwrite_title: bool) -> str:
        if ch.source_mode != Channel.SourceMode.BOT:
            return "ℹ️ برای این روش دریافت، نام کاربری عمومی کانال را نگه دارید."
        try:
            info = get_client(ch.bot.platform, ch.bot.token).get_chat(ch.external_id)
        except PlatformError as e:
            return f"❌ {e}"
        if overwrite_title and info.get("title"):
            ch.title = info["title"]
        ch.username = info.get("username") or ""
        if info.get("id") is not None and not Channel.objects.filter(bot=ch.bot, external_id=str(info["id"])).exclude(pk=ch.pk).exists():
            ch.external_id = str(info["id"])
        ch.save()
        return "✅ به‌روز شد."

    def create(self, user, values, arg):
        bot = Bot.objects.filter(owner=user, pk=values["bot"]).first()
        if bot is None:
            raise ValueError("ربات نامعتبر است.")
        ch = Channel(owner=user, bot=bot, external_id=values["external_id"],
                     title=values.get("title") or values["external_id"])
        try:
            ch.full_clean()
        except ValidationError as e:
            raise ValueError(errors(e))
        ch.save()
        self._sync(ch, overwrite_title=not values.get("title"))
        return ch

    def run_action(self, ctx, obj, action):
        return self._sync(obj, overwrite_title=True) if action == "sync" else ""

    def delete_warning(self, o):
        return "قوانین کپی مربوط به این کانال هم حذف می‌شوند."


class RulesSection(Section):
    key, title = "rules", "🔁 قوانین کپی"
    toggles = {"is_active": "فعال", "skip_ads": "حذف تبلیغات", "replace_signature": "جایگزینی امضا",
               "sync_edits": "همگام‌سازی ویرایش", "use_llm": "استفاده از هوش مصنوعی"}
    create_steps = [
        Step("source", "کانال مبدأ (کپی از کدام کانال؟):", "choice", choices=_source_channels),
        Step("destination", "کانال مقصد (در کدام کانال منتشر شود؟):", "choice", choices=_dest_channels),
        Step("mode", "کدام پیام‌ها کپی شوند؟", "choice", choices=list(CopyRule.Mode.choices)),
    ]
    edit_steps = {
        "mode": Step("mode", "کدام پیام‌ها کپی شوند؟", "choice", choices=list(CopyRule.Mode.choices), label="نوع پیام"),
        "prefix": Step("prefix", "متن بالای پیام را بفرستید.", optional=True, label="متن ابتدا"),
        "suffix": Step("suffix", "متن پایین پیام را بفرستید. با پاک کردن، امضای مقصد استفاده می‌شود.",
                       optional=True, label="متن انتها"),
        "replacements": Step("replacements", "در هر خط یک تغییر بنویسید، مانند «خبر => گزارش» یا «🔴 => 🟢». برای حذف فقط عبارت را بنویسید.",
                             optional=True, label="کلمات و شکلک‌ها"),
        "logo_action": Step("logo_action", "با لوگوهای مبدأ چه شود؟", "choice",
                            choices=CopyRule.LogoAction.choices, label="لوگوی عکس"),
        "dedup_policy": Step("dedup_policy", "با خبر تکراری چه شود؟", "choice",
                             choices=list(CopyRule.DedupPolicy.choices), label="خبر تکراری"),
        "dedup_window_days": Step("dedup_window_days", "بازه بررسی تکراری (۱ تا ۳۰ روز):", "int", min=1, max=30,
                                  label="بازه (روز)"),
        "dedup_threshold": Step("dedup_threshold", "آستانه شباهت (۵۰ تا ۱۰۰ درصد):", "float", parse=_threshold,
                                label="آستانه شباهت"),
    }

    def scope(self, user):
        return CopyRule.objects.filter(owner=user).select_related("source", "destination").order_by("-id")

    def label(self, o):
        return f"{ON if o.is_active else OFF} {o.source.title} ➜ {o.destination.title}"

    def detail(self, o):
        return (f"🔁 {o.source.title} ➜ {o.destination.title}\nنوع پیام: {o.get_mode_display()}\n"
                f"ابتدا: {snippet(o.prefix, 80) or '—'}\nانتها: {snippet(o.suffix, 80) or 'امضای مقصد'}\n"
                f"تغییرات: {snippet(o.replacements, 120) or '—'}\nلوگو: {o.get_logo_action_display()}\n"
                f"خبر تکراری: {o.get_dedup_policy_display()} (بازه {o.dedup_window_days} روز، "
                f"آستانه {round(o.dedup_threshold * 100)}٪)")

    def create(self, user, values, arg):
        src = Channel.objects.select_related("bot").filter(owner=user, pk=values["source"]).first()
        dst = Channel.objects.select_related("bot").filter(owner=user, pk=values["destination"]).first()
        if not (src and dst):
            raise ValueError("کانال نامعتبر است.")
        rule = CopyRule(owner=user, source=src, destination=dst, mode=values["mode"])
        try:
            rule.full_clean()
        except ValidationError as e:
            raise ValueError(errors(e))
        rule.save()
        return rule

class PendingSection(Section):
    key, title = "pending", "🔔 در انتظار تأیید"
    creatable = deletable = False
    actions = {"approve": "✅ منتشر کن", "reject": "❌ رد کن"}

    def scope(self, user):
        return (PendingShare.objects.filter(rule__owner=user, status=PendingShare.Status.PENDING)
                .select_related("rule__source", "rule__destination").order_by("-id"))

    def label(self, o):
        return f"{round(o.similarity * 100)}٪ · {snippet(o.final_text, 40)}"

    def detail(self, o):
        return (f"🔔 خبر تکراری احتمالی\nمقصد: {o.rule.destination.title}\nمنبع: {o.rule.source.title}\n"
                f"شباهت: {round(o.similarity * 100)}٪ · کانال‌های مشابه دیگر: {o.similar_count}\n\n"
                f"📩 پیام جدید:\n{snippet(o.final_text, 600)}\n\n📌 پیام مشابه قبلی:\n{snippet(o.match_text, 400)}")

    def run_action(self, ctx, obj, action):
        from pipeline.tasks import resolve_pending
        ok = resolve_pending(obj.pk, action == "approve", ctx.platform)
        if not ok:
            return "قبلاً تصمیم‌گیری شده است."
        return "✅ منتشر می‌شود." if action == "approve" else "❌ رد شد."


class LogsSection(Section):
    key, title = "logs", "📜 گزارش‌ها"
    creatable = deletable = False
    actions = {"wrong": "↩️ امضا نبود (یادگیری)", "ad": "🚫 این تبلیغ بود (یادگیری)"}
    FILTERS = [("all", "همه"), ("failed", "ناموفق"), ("skipped", "رد شده"), ("awaiting", "در انتظار"),
               ("copied", "کپی شده")]

    def scope(self, user):
        return (MessageLog.objects.filter(rule__owner=user)
                .select_related("rule__source", "rule__destination").order_by("-id"))

    def queryset(self, user, arg=None):
        qs = self.scope(user)
        return qs.filter(status=arg) if arg in {k for k, _ in self.FILTERS if k != "all"} else qs

    def list_filters(self, arg):
        cur = arg or "all"
        btns = [(("• " if k == cur else "") + l, f"s:logs:list:0:{k}") for k, l in self.FILTERS]
        return [btns[:3], btns[3:]]

    def label(self, o):
        icon = {"copied": "✅", "skipped": "⏭", "failed": "❌", "awaiting": "⏳", "pending": "…"}.get(o.status, "")
        return f"{icon} {snippet(o.preview, 40) or '(بدون متن)'}"

    def detail(self, o):
        lines = [f"{o.get_status_display()} · {o.rule}", f"پیش‌نمایش: {snippet(o.preview, 200) or '—'}"]
        if o.skip_reason:
            lines.append(f"دلیل: {o.skip_reason}")
        if o.error:
            lines.append(f"خطا: {snippet(o.error, 200)}")
        for r in (o.removed_lines or [])[:5]:
            lines.append(f"✂️ {snippet(r.get('line', ''), 60)} ({r.get('reason')})")
        for match in o.logo_matches[:8]:
            if match.get("removed_file"):
                kind = "گیف" if match["removed_file"] == "gif" else "عکس"
                lines.append(f"حذف فایل {match['image']} به دلیل تطابق با {kind} نمونهٔ {match['slot']}")
                continue
            lines.append(f"🖼 لوگوی {match['slot']} در عکس {match['image']} ({match['score']:.0%})")
        return "\n".join(lines)

    def run_action(self, ctx, obj, action):
        from intelligence import feedback
        from intelligence.embeddings import AITransientError
        if action == "wrong":
            n = feedback.mark_wrong_removals(obj)
            return f"✅ {n} خط به‌عنوان محتوا علامت خورد." if n else "خطی برای اصلاح نبود."
        if action == "ad":
            if obj.source_mode != Channel.SourceMode.BOT:
                return "یادگیری تبلیغ برای این روش دریافت غیرفعال است."
            try:
                ok = feedback.mark_ad(obj)
            except AITransientError:
                return "⚠️ سرویس embedding در دسترس نیست."
            return "✅ به نمونه‌های تبلیغ اضافه شد." if ok else "متن برای یادگیری کافی نیست."
        return ""


class KeywordSection(Section):
    key, title = "kw", "🔑 کلمات کلیدی کانال"
    parent_section, parent_field = "channels", "channel"
    create_steps = [Step("keyword", "کلمه یا عبارت را بفرستید (نام کانال، آیدی، «را دنبال کنید»…):")]
    edit_steps = {"keyword": Step("keyword", "کلمه یا عبارت جدید:", label="کلمه کلیدی")}

    def scope(self, user):
        return ChannelKeyword.objects.filter(channel__owner=user).order_by("keyword")

    def label(self, o):
        return f"🔑 {o.keyword}"

    def create(self, user, values, arg):
        ch = Channel.objects.filter(owner=user, pk=arg).first()
        if ch is None:
            raise ValueError("کانال یافت نشد.")
        keyword = values["keyword"].strip()
        item = ChannelKeyword(channel=ch, keyword=keyword)
        item.clean_fields()
        return ChannelKeyword.objects.get_or_create(
            channel=ch, keyword=keyword, defaults={"kind": ChannelKeyword.Kind.HINT})[0]


class SigPatternSection(Section):
    key, title = "sp", "✂️ الگوهای امضای کانال"
    parent_section, parent_field = "channels", "source"
    toggles = {"is_active": "فعال", "is_regex": "regex"}
    edit_steps = {"pattern": Step("pattern", "عبارت جدید امضا:", label="عبارت")}
    create_steps = [
        Step("pattern", "عبارت امضایی که باید حذف شود را بفرستید:"),
        Step("is_regex", "نوع الگو:", "choice", choices=[("0", "عبارت ساده"), ("1", "regex")]),
    ]

    def scope(self, user):
        return SignaturePattern.objects.filter(source__owner=user).order_by("id")

    def label(self, o):
        return f"{ON if o.is_active else OFF} {snippet(o.pattern, 45)}"

    def create(self, user, values, arg):
        ch = Channel.objects.filter(owner=user, pk=arg).first()
        if ch is None:
            raise ValueError("کانال یافت نشد.")
        return SignaturePattern.objects.create(source=ch, pattern=values["pattern"], is_regex=values["is_regex"] == "1")


class LineStatSection(Section):
    key, title = "ls", "🧾 خطوط پرتکرار (یادگیری امضا)"
    parent_section, parent_field = "channels", "channel"
    creatable = deletable = False
    actions = {"sig": "✂️ امضاست", "content": "📰 محتواست", "unknown": "❔ نامشخص"}
    ICON = {"signature": "✂️", "content": "📰", "unknown": "❔"}

    def scope(self, user):
        return LineStat.objects.filter(channel__owner=user).order_by("-count", "-id")

    def queryset(self, user, arg=None):
        return super().queryset(user, arg).filter(count__gte=2)

    def label(self, o):
        return f"{self.ICON.get(o.verdict, '')} {o.count}× {snippet(o.sample, 35)}"

    def detail(self, o):
        by = o.get_decided_by_display() if o.decided_by else "—"
        return (f"{o.sample}\n\nتعداد: {o.count} (ابتدا {o.head_count} / انتها {o.tail_count})\n"
                f"برچسب: {o.get_verdict_display()} ({by})")

    def run_action(self, ctx, obj, action):
        verdict = {"sig": LineStat.Verdict.SIGNATURE, "content": LineStat.Verdict.CONTENT,
                   "unknown": LineStat.Verdict.UNKNOWN}[action]
        by = LineStat.DecidedBy.NONE if action == "unknown" else LineStat.DecidedBy.ADMIN
        LineStat.objects.filter(pk=obj.pk).update(verdict=verdict, decided_by=by)
        cache.delete(f"sig:known:{obj.channel_id}")
        return "✅ ذخیره شد."


class AdKeywordSection(Section):
    key, title = "adkw", "🚫 کلمات تبلیغاتی"
    channel_step = Step("channel", "کانال مبدأ (برای همهٔ کانال‌ها رد کنید):", "choice",
                        choices=_any_channel, optional=True, label="کانال")
    create_steps = [Step("keyword", "کلمه یا عبارتی که پیام‌های دارای آن تبلیغ حساب شوند:"), channel_step]
    edit_steps = {"keyword": Step("keyword", "کلمه یا عبارت جدید:", label="کلمه تبلیغاتی"),
                  "channel": channel_step}

    def scope(self, user):
        return AdKeyword.objects.filter(owner=user).order_by("keyword")

    def label(self, o):
        return f"🚫 {o.keyword}"

    def detail(self, obj):
        return f"🚫 {obj.keyword}\n{obj.channel.title if obj.channel else 'همهٔ کانال‌ها'}"

    @staticmethod
    def _channel(user, value):
        if value is None:
            return None
        channel = Channel.objects.filter(owner=user, pk=value).first()
        if channel is None:
            raise ValueError("کانال نامعتبر است.")
        return channel

    def create(self, user, values, arg):
        channel = self._channel(user, values.get("channel"))
        keyword = values["keyword"].strip()
        item = AdKeyword(owner=user, channel=channel, keyword=keyword)
        item.full_clean()
        return AdKeyword.objects.get_or_create(owner=user, channel=channel, keyword=keyword)[0]

    def set_value(self, obj, field, value, ctx):
        if field == "channel":
            obj.channel = self._channel(ctx.user, value)
            obj.save(update_fields=["channel", "updated_at"])
        else:
            super().set_value(obj, field, value, ctx)


class AdExampleSection(Section):
    key, title = "ads", "🧠 نمونه‌های تبلیغ"
    creatable = False

    def scope(self, user):
        return AdExample.objects.filter(owner=user).order_by("-id")

    def detail(self, obj):
        return f"{obj.get_origin_display()}\n\n{obj.text}"


SECTIONS = {s.key: s for s in (
    BotsSection(), ChannelsSection(), RulesSection(), PendingSection(), LogsSection(),
    KeywordSection(), SigPatternSection(), LineStatSection(), AdKeywordSection(), AdExampleSection())}

MAIN_MENU = [("bots", "🤖 ربات‌ها"), ("channels", "📢 کانال‌ها"), ("rules", "🔁 قوانین کپی"),
             ("pending", "🔔 در انتظار تأیید"), ("logs", "📜 گزارش‌ها"), ("adkw", "🚫 کلمات تبلیغاتی"),
             ("ads", "🧠 نمونه‌های تبلیغ")]
