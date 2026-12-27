import json
from io import BytesIO
from unittest.mock import Mock, call, patch

import httpx
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw

from bots.models import Bot, Branding, Channel
from intelligence.models import ChannelKeyword
from intelligence.signatures import channel_hints
from platforms.base import IncomingMessage, MediaType, SentMessage
from routing.models import AdApproval, AdKeyword, CopyRule, MessageLog

from .tasks import analyze_message, publish_message, queue_channel_message
from .context import Context, Skip
from .runner import analyze_text
from .steps import ads, filters
from .steps.media import prepare_item
from .steps.publish import publish


def png(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@override_settings(
    FERNET_KEY=Fernet.generate_key().decode(),
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class ChannelAnalysisTests(TestCase):
    def test_customer_daily_stats_link_to_scoped_message_log(self):
        user = self.source.owner
        call_command("setup_groups")
        user.is_staff = True
        user.save()
        user.groups.add(Group.objects.get(name="customers"))
        MessageLog.objects.create(rule=self.rule, source_message_id="daily-copied", status="copied")
        MessageLog.objects.create(rule=self.rule, source_message_id="daily-failed", status="failed")
        self.client.force_login(user)
        dashboard = self.client.get(reverse("admin:index"))
        self.assertNotContains(dashboard, "recent-actions-module")
        self.assertNotContains(dashboard, "آمار خطوط")
        row, = dashboard.context["daily"]
        self.assertContains(dashboard, 'id="cl-trend"')
        self.assertContains(dashboard, 'id="cl-share"')
        self.assertContains(dashboard, 'dir="rtl"')
        for asset in ("copylover.css", "copylover.js", "mobile-tables.js"):
            self.assertContains(dashboard, f"admin/{asset}?v=")
        for chart in ("trend", "ring"):
            self.assertContains(dashboard, f"height:var(--cl-{chart}-height,14rem)")
        self.assertEqual(len(dashboard.context["chart"]["days"]), 7)
        self.assertEqual(dashboard.context["chart"]["rows"], [
            {"day": 6, "route": self.rule.pk, "copied": 1, "failed": 1, "skipped": 0, "pending": 0}])
        self.assertEqual((row["copied"], row["failed"]), (1, 1))
        logs = self.client.get(row["url"])
        self.assertEqual(logs.status_code, 200)
        self.assertEqual(logs.context["cl"].result_count, 2)

    def test_remembered_ad_correction_applies_only_to_that_rule(self):
        source = self.source
        source.source_mode = "bale_forward"
        source.save(update_fields=["source_mode"])
        message = IncomingMessage("bale", "@source", "channel", "234", source_mode="bale_forward",
                                  text="گزارش قیمت و تخفیف بازار")
        analyze_message(self.rule.pk, message.to_dict())
        log = MessageLog.objects.get(rule=self.rule)
        self.assertEqual(log.skip_reason, "ad_signals")
        self.client.force_login(get_user_model().objects.create_superuser("review-admin"))
        with patch("pipeline.tasks.publish_message.delay"):
            self.client.post(reverse("admin:approve_ad", args=[log.pk]), {"remember": "1"})
        self.assertTrue(AdApproval.objects.filter(rule=self.rule).exists())
        analyze_text(Context(self.rule, message))
        other_destination = Channel.objects.create(bot=source.bot, title="Other", external_id="-1003")
        other_rule = CopyRule.objects.create(source=source, destination=other_destination)
        with self.assertRaisesRegex(Skip, "ad_signals"):
            analyze_text(Context(other_rule, message))
        AdKeyword.objects.create(owner=source.owner, channel=source, keyword="بازار")
        with self.assertRaisesRegex(Skip, "ad_keyword"):
            analyze_text(Context(self.rule, message))

    def test_preview_uses_saved_inactive_rule_without_sending(self):
        admin = get_user_model().objects.create_superuser("preview-admin")
        self.client.force_login(admin)
        CopyRule.objects.filter(pk=self.rule.pk).update(is_active=False, mode="clean_text")
        with patch("pipeline.tasks.publish_message.delay") as publish:
            response = self.client.post(reverse("admin:preview_copyrule", args=[self.rule.pk]),
                                        {"text": "خبر https://example.com", "media_type": "photo"})
        self.assertEqual(response.context["result"], {"parts": ["خبر"], "caption": None, "has_media": False})
        publish.assert_not_called()
        self.assertFalse(MessageLog.objects.exists())

    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user("owner")
        bot = Bot.objects.create(owner=user, platform="telegram", name="Test", token="test")
        cls.source = Channel.objects.create(bot=bot, title="Source", external_id="-1001")
        cls.destination = Channel.objects.create(bot=bot, title="Destination", external_id="-1002")
        cls.rule = CopyRule.objects.create(source=cls.source, destination=cls.destination)

    def test_mohamadreza_copy_channel_to_two_user_channels(self):
        user = get_user_model().objects.create_user("mohamadreza")
        bot = Bot.objects.create(owner=user, platform="eitaa", name="Local test", token="dummy")
        source = Channel.objects.create(bot=bot, title="Copy", external_id="@test_source",
                                        source_mode=Channel.SourceMode.EITAA_PUBLIC)
        source.keywords.create(keyword="خبر", replacement="گزارش")
        first = Channel.objects.create(bot=bot, title="Test A", external_id="-11")
        second = Channel.objects.create(bot=bot, title="Test B", external_id="-12")
        Branding.objects.create(channel=first, signature="امضای قدیمی")
        a = CopyRule.objects.create(source=source, destination=first, prefix="بالا", suffix="پایین",
                                    mode=CopyRule.Mode.TEXT_ONLY, replacements="خبر => فوری\n🔴 => 🟢\nحذف",
                                    skip_ads=False, replace_signature=False)
        b = CopyRule.objects.create(source=source, destination=second, replacements="🔴",
                                    skip_ads=False, replace_signature=False)
        a.full_clean()
        b.full_clean()
        source.set_watching(True)
        source.refresh_from_db()
        msg = IncomingMessage("eitaa", "@test_source", "channel", "local-test", source_mode="eitaa_public",
                              text="🔴 خبر حذف", watch_started_at=source.watch_started_at.isoformat(),
                              published_at=(timezone.now() + timezone.timedelta(seconds=1)).isoformat())
        api = Mock(text_limit=4096, send_text=Mock(return_value=SentMessage("1")))
        with (patch("pipeline.tasks.analyze_message.delay", side_effect=analyze_message.run),
              patch("pipeline.tasks.publish_message.delay", side_effect=publish_message.run),
              patch("pipeline.steps.publish.get_client", return_value=api)):
            queue_channel_message(source, msg)
        self.assertCountEqual(api.send_text.call_args_list, [
            call("-11", "بالا\n\n🟢 فوری\n\nپایین"), call("-12", "گزارش حذف")])
        msg.media_type = MediaType.PHOTO
        with self.assertRaisesRegex(Skip, "mode_text_only"):
            filters.run(Context(a, msg))
        call_command("setup_groups", verbosity=0)
        user.is_staff = True
        user.save()
        user.groups.add(Group.objects.get(name="customers"))
        self.client.force_login(user)
        for role, expected in [("source", {source.pk}), ("destination", {first.pk, second.pk})]:
            page = self.client.get(reverse("admin:bots_channel_changelist"), {"role": role})
            self.assertEqual({row.pk for row in page.context["cl"].result_list}, expected)
        page = self.client.get(reverse("admin:routing_copyrule_change", args=[a.pk]))
        for name in ("prefix", "suffix", "replacements", "logo_action"):
            self.assertContains(page, f'name="{name}"')

    def test_invalid_rule_customizations(self):
        for value in ("=> missing", "one => two\nONE"):
            self.rule.replacements = value
            with self.assertRaises(ValidationError):
                self.rule.full_clean()
        self.rule.replacements = ""
        self.rule.logo_action = CopyRule.LogoAction.REMOVE
        with self.assertRaises(ValidationError):
            self.rule.full_clean()

    def test_keyword_limit_is_per_channel_and_existing_keywords_can_be_edited(self):
        for number in range(10):
            ChannelKeyword.objects.create(channel=self.source, keyword=f"keyword {number}", kind="hint")
        extra = ChannelKeyword(channel=self.source, keyword="extra")
        with self.assertRaises(ValidationError):
            extra.full_clean()
        with self.assertRaises(ValidationError):
            extra.save()

        keyword = self.source.keywords.first()
        keyword.keyword = "replacement"
        keyword.save()
        self.assertIn("replacement", channel_hints(self.source)[0])
        extra.channel = self.destination
        extra.save()
        extra.channel = self.source
        with self.assertRaises(ValidationError):
            extra.save()

    def test_clean_text_publishes_caption_without_links_or_attachments(self):
        self.rule.mode = CopyRule.Mode.CLEAN_TEXT
        self.rule.skip_ads = False
        self.rule.save()
        Branding.objects.create(channel=self.destination, signature="کپی لاور | https://example.com")
        message = IncomingMessage(
            "telegram", "-1001", "channel", "35",
            text="[♦️](https://web.eitaa.com/assets/img/emoji/2666.png) خبر نمونه\n"
                 "[khabarfoori.com](https://search.eitaa.com/?url=https://khabarfoori.com) | @sample",
            media_type=MediaType.PHOTO, album=[{"media_type": "photo", "file_id": "photo"}],
        )
        ctx = Context(self.rule, message)
        analyze_text(ctx)
        log = MessageLog.objects.create(rule=self.rule, source_message_id=message.message_id, status="pending")
        api = Mock(text_limit=4096, send_text=Mock(return_value=SentMessage("99")))
        with patch("pipeline.steps.publish.get_client", return_value=api):
            publish_message(log.pk, message.to_dict(), ctx.text)
        api.send_text.assert_called_once_with("-1002", "♦️ خبر نمونه\n\nکپی لاور")
        api.send_media.assert_not_called()
        api.send_album.assert_not_called()
        log.refresh_from_db()
        self.assertEqual(log.status, "copied")
        self.assertFalse(log.has_media)

        message.text = "https://example.com/photo"
        with self.assertRaisesRegex(Skip, "empty_without_links"):
            analyze_text(Context(self.rule, message))

    def test_phrase_and_link_edits_are_applied_once(self):
        self.rule.mode = CopyRule.Mode.CLEAN_TEXT
        self.rule.skip_ads = False
        self.rule.replace_signature = False
        self.source.keywords.create(keyword="خبر", replacement="خبر امروز")
        self.source.keywords.create(keyword="خبر فوری", replacement="خبر منتخب")
        self.source.keywords.create(keyword="تکرار")
        self.source.keywords.create(keyword="example.org", replacement="منبع")
        self.source.keywords.create(kind="links", replacement="ادامه")
        msg = IncomingMessage("eitaa", "source", "channel", "7", source_mode="eitaa_public",
                              text="🎥 خبر فوری تکرار https://example.org/1 و test.com")
        ctx = Context(self.rule, msg)
        analyze_text(ctx)
        self.assertEqual(ctx.text, "🎥 خبر منتخب منبع و ادامه")

    def test_ad_review_dashboard_scoping_and_one_send(self):
        user = self.source.owner
        call_command("setup_groups")
        user.is_staff = True
        user.save()
        group = Group.objects.get(name="customers")
        user.groups.add(group)
        msg = IncomingMessage("telegram", "-1001", "channel", "111", text="#تبلیغ متن نمونه")
        analyze_message(self.rule.pk, msg.to_dict())
        log = MessageLog.objects.get(rule=self.rule)
        self.assertTrue(log.review_data)
        approve = reverse("admin:approve_ad", args=[log.pk])
        other = get_user_model().objects.create_user("other", is_staff=True)
        other.groups.add(group)
        self.client.force_login(other)
        self.assertEqual(self.client.post(approve).status_code, 404)
        self.assertEqual(self.client.get(reverse("admin:index")).context["stats"][0][1], 0)
        self.client.force_login(user)
        dashboard = self.client.get(reverse("admin:index"))
        self.assertEqual(dashboard.context["stats"][-1][1], 1)
        review = self.client.get(reverse("admin:routing_messagelog_change", args=[log.pk]))
        self.assertContains(review, "تبلیغ نیست، ارسال کن")
        self.assertContains(review, "copylover-help")
        self.assertEqual(self.client.get(approve).status_code, 405)
        with patch("pipeline.tasks.publish_message.delay") as publish_once:
            self.client.post(approve)
            self.client.post(approve)
            publish_once.assert_called_once_with(log.pk, msg.to_dict(), msg.text)

    def test_album_logs_scaled_source_logo_and_reuses_same_bot_file_ids(self):
        logo = Image.new("RGBA", (90, 60), (0, 0, 0, 0))
        draw = ImageDraw.Draw(logo)
        draw.rounded_rectangle((1, 1, 88, 58), radius=12, fill="#202020")
        draw.polygon([(17, 44), (37, 10), (57, 48)], fill="#fafafa")
        draw.ellipse((54, 17, 80, 41), fill="#a0a0a0")
        Branding.objects.create(channel=self.source, logo_4=ContentFile(png(logo), "source-logo.png"))

        blank = Image.new("RGB", (432, 280), "#8f9691")
        photo = blank.copy()
        stamp = logo.resize((66, 44), Image.Resampling.LANCZOS)
        photo.paste(stamp, (120, 110), stamp)
        msg = IncomingMessage(platform="telegram", chat_id="-1001", chat_type="channel", message_id="11",
                              media_type=MediaType.PHOTO,
                              album=[{"media_type": "photo", "file_id": "blank"},
                                     {"media_type": "photo", "file_id": "branded"}])
        log = MessageLog.objects.create(rule=self.rule, source_message_id=msg.message_id,
                                        status=MessageLog.Status.PENDING)
        bot_api = Mock(can_album=True, caption_limit=1024)
        images = {"blank": png(blank), "branded": png(photo)}
        bot_api.download_file_to.side_effect = lambda file_id, output: output.write(images[file_id])
        bot_api.send_album.return_value = [SentMessage("21"), SentMessage("22")]
        with patch("pipeline.steps.publish.get_client", return_value=bot_api):
            publish_message(log.pk, msg.to_dict(), "")

        log.refresh_from_db()
        self.assertEqual(log.status, MessageLog.Status.COPIED)
        match, = log.logo_matches
        self.assertEqual((match["image"], match["slot"]), (2, 4))
        self.assertAlmostEqual(match["box"][0], 120, delta=5)
        self.assertAlmostEqual(match["box"][1], 110, delta=5)
        items = bot_api.send_album.call_args.args[1]
        self.assertEqual([item.file for item in items], ["blank", "branded"])

    @override_settings(
        LLM_PROVIDERS=[{"name": "test", "base_url": "https://example.invalid", "api_key": "test", "model": "test"}],
        CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                            "LOCATION": "public-ad-test"}},
    )
    def test_public_ad_uses_ai_without_embeddings_and_can_opt_out(self):
        message = IncomingMessage("eitaa", "source", "channel", "10",
                                  text="فرصتی برای یادگیری از راه دور", source_mode="eitaa_public")
        ctx = Context(self.rule, message)
        response = httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"ad": True, "confidence": 0.9})}}],
        })
        with (patch("intelligence.llm._http.post", return_value=response) as post,
              patch.object(Context, "get_fp") as fingerprint):
            with self.assertRaisesRegex(Skip, "ad_llm"):
                ads.run(ctx)
            post.assert_called_once()
            prompt = post.call_args.kwargs["json"]["messages"][-1]["content"]
            self.assertIn(message.text, prompt)
            self.assertIn(self.destination.title, prompt)
            post.reset_mock()
            self.rule.use_llm = False
            ads.run(ctx)
            post.assert_not_called()
            fingerprint.assert_not_called()

    def test_replaces_detected_source_logo_in_public_photo(self):
        logo = Image.new("RGB", (72, 48), "#252525")
        draw = ImageDraw.Draw(logo)
        draw.polygon([(8, 41), (32, 4), (61, 43)], fill="#fbfbfb")
        draw.rectangle((50, 5, 65, 16), fill="#a0a0a0")
        Branding.objects.create(channel=self.source, logo=ContentFile(png(logo), "source.png"))
        replacement = Image.new("RGBA", (60, 30))
        ImageDraw.Draw(replacement).rectangle((25, 10, 34, 19), fill="#ff0000")
        Branding.objects.create(channel=self.destination, apply_logo=True,
                                logo=ContentFile(png(replacement), "destination.png"))
        photo = Image.new("RGB", (360, 240), "#adc4a0")
        photo.paste(logo, (80, 60))
        message = IncomingMessage("eitaa", "source", "channel", "10",
                                  media_type=MediaType.PHOTO, source_mode="eitaa_public")
        ctx = Context(CopyRule.objects.select_related("source__branding", "destination__branding")
                      .get(pk=self.rule.pk), message)
        with patch("platforms.eitaa.public_preview.download_media", return_value=png(photo)):
            data = prepare_item(ctx, Mock(), MediaType.PHOTO, "preview-photo")
        self.assertEqual(len(ctx.logo_matches), 1)
        with Image.open(BytesIO(data)) as result:
            red, green, _ = result.getpixel((116, 84))
            self.assertGreater(red - green, 100)
            for actual, expected in zip(result.getpixel((90, 68)), (173, 196, 160)):
                self.assertAlmostEqual(actual, expected, delta=20)

        ctx.rule.destination.branding.apply_logo = False
        with patch("platforms.eitaa.public_preview.download_media", return_value=png(photo)):
            ctx.rule.logo_action = CopyRule.LogoAction.REPLACE
            self.assertEqual(prepare_item(ctx, Mock(), MediaType.PHOTO, "photo"), data)
            ctx.rule.logo_action = CopyRule.LogoAction.REMOVE
            removed = prepare_item(ctx, Mock(), MediaType.PHOTO, "photo")
            with Image.open(BytesIO(removed)) as result:
                for actual, expected in zip(result.getpixel((116, 84)), (173, 196, 160)):
                    self.assertAlmostEqual(actual, expected, delta=20)
            ctx.rule.logo_action = CopyRule.LogoAction.KEEP
            self.assertEqual(prepare_item(ctx, Mock(), MediaType.PHOTO, "photo"), png(photo))

    def test_public_source_admin_saves_watch_setting_and_owner_scoped_ad_keyword(self):
        call_command("setup_groups", verbosity=0)
        user = self.source.owner
        user.is_staff = True
        user.save(update_fields=["is_staff"])
        user.groups.add(Group.objects.get(name="customers"))
        self.client.force_login(user)
        bot = Bot.objects.create(owner=user, platform="eitaa", name="Eitaa", token="test")
        data = {"title": "Public source", "bot": bot.pk, "external_id": "@example",
                "source_mode": Channel.SourceMode.EITAA_PUBLIC, "watch_public": "on",
                "branding-TOTAL_FORMS": 1, "branding-INITIAL_FORMS": 0, "branding-0-logo_position": "br"}
        response = self.client.post(reverse("admin:bots_channel_add"), data)
        self.assertRedirects(response, reverse("admin:bots_channel_changelist"))
        channel = bot.channels.get()
        self.assertIsNotNone(channel.watch_started_at)
        data.pop("watch_public")
        data.update({
            "signature_patterns-TOTAL_FORMS": 0, "signature_patterns-INITIAL_FORMS": 0,
            "keywords-TOTAL_FORMS": 0, "keywords-INITIAL_FORMS": 0,
            "adkeyword_set-TOTAL_FORMS": 1, "adkeyword_set-INITIAL_FORMS": 0,
            "adkeyword_set-0-keyword": "رزرو تبلیغ",
        })
        response = self.client.post(reverse("admin:bots_channel_change", args=[channel.pk]), data)
        self.assertRedirects(response, reverse("admin:bots_channel_changelist"))
        channel.refresh_from_db()
        self.assertIsNone(channel.watch_started_at)
        self.assertTrue(AdKeyword.objects.filter(owner=user, channel=channel, keyword="رزرو تبلیغ").exists())
        response = self.client.get(reverse("admin:routing_copyrule_add"))
        channels = response.context["adminform"].form.fields["destination"].queryset
        self.assertNotIn(channel, channels)
        self.assertIn(self.destination, channels)

    def test_public_album_spools_uploads_and_closes_files_even_on_failure(self):
        message = IncomingMessage(
            "eitaa", "source", "channel", "11", source_mode="eitaa_public",
            album=[{"media_type": "video", "file_id": str(i)} for i in range(2)],
        )
        ctx = Context(self.rule, message)
        ctx.text = "Album caption"
        files = []

        def download(file_id, output):
            output.write(file_id.encode())
            files.append(output)

        def upload(chat, items, caption):
            self.assertEqual(caption, "Album caption")
            self.assertEqual([item.file.read() for item in items], [b"0", b"1"])
            raise RuntimeError("Simulated upload failure")

        bot_api = Mock(can_album=True, caption_limit=1024, send_album=Mock(side_effect=upload))
        with (patch("platforms.eitaa.public_preview.download_media", side_effect=download),
              patch("pipeline.steps.publish.get_client", return_value=bot_api)):
            with self.assertRaisesRegex(RuntimeError, "Simulated upload failure"):
                publish(ctx)
        self.assertEqual(len(files), 2)
        self.assertTrue(all(file.closed for file in files))
