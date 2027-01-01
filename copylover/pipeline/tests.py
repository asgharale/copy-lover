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
    def test_destination_activity_and_cross_midnight_quiet_hours(self):
        from datetime import time
        from django.utils.timezone import make_aware
        from datetime import datetime

        self.destination.delivery_enabled = False
        self.assertFalse(self.destination.destination_is_open())
        self.destination.delivery_enabled = True
        self.destination.quiet_start = time(23)
        self.destination.quiet_end = time(7)
        self.assertFalse(self.destination.destination_is_open(make_aware(datetime(2026, 1, 1, 23, 30))))
        self.assertFalse(self.destination.destination_is_open(make_aware(datetime(2026, 1, 2, 6, 59))))
        self.assertTrue(self.destination.destination_is_open(make_aware(datetime(2026, 1, 2, 12))))

    def test_locked_destination_skips_without_sending(self):
        self.destination.delivery_enabled = False
        self.destination.save(update_fields=["delivery_enabled"])
        msg = IncomingMessage("telegram", "-1001", "channel", "destination-paused", text="متن")
        log = MessageLog.objects.create(rule=self.rule, source_message_id=msg.message_id,
                                        status=MessageLog.Status.PENDING)
        with patch("pipeline.tasks.publish_message.delay"):
            publish_message(log.pk, msg.to_dict(), msg.text)
        log.refresh_from_db()
        self.assertEqual(log.status, MessageLog.Status.SKIPPED)
        self.assertEqual(log.skip_reason, "destination_paused")
    @staticmethod
    def animation(end="blue"):
        buf = BytesIO()
        Image.new("RGB", (64, 64), "red").save(
            buf, "GIF", save_all=True, duration=500,
            append_images=[Image.new("RGB", (64, 64), end)])
        return buf.getvalue()

    def test_pin_notices_only(self):
        msg = IncomingMessage("eitaa", "news", "channel", "1")
        for mode in ("all", "clean_text"):
            self.rule.mode = mode
            for msg.text in ("سنجاق پیغام", "📌 پیام سنجاق شد.", "پیام فلان سنجاق شد", "پیامی را سنجاق کرد"):
                with self.assertRaisesRegex(Skip, "pin_notice"):
                    filters.run(Context(self.rule, msg))
            msg.text = "چرا پیام سنجاق شد؟ متن کامل خبر"
            filters.run(Context(self.rule, msg))

    def test_customer_can_replace_and_clear_all_seven_files(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        call_command("setup_groups", verbosity=0)
        user = self.source.owner
        user.is_staff = True
        user.save()
        user.groups.add(Group.objects.get(name="customers"))
        self.client.force_login(user)
        url = reverse("admin:bots_channel_change", args=[self.source.pk])
        data = {"title": self.source.title, "bot": self.source.bot_id, "external_id": self.source.external_id,
                "source_mode": "bot", "branding-TOTAL_FORMS": 1, "branding-INITIAL_FORMS": 0,
                "branding-0-logo_position": "br", "delivery_enabled": "on"}
        for prefix in ("signature_patterns", "keywords", "adkeyword_set"):
            data.update({prefix + "-TOTAL_FORMS": 0, prefix + "-INITIAL_FORMS": 0})
        slots = Branding.STICKER_FILTERS + Branding.PHOTO_FILTERS + Branding.GIF_FILTERS
        for color in ("blue", "green"):
            still = png(Image.new("RGB", (64, 64), color))
            uploads = {"branding-0-" + name: (SimpleUploadedFile("clip.gif", self.animation(color))
                       if name in Branding.GIF_FILTERS else SimpleUploadedFile("still.png", still)) for name in slots}
            self.assertEqual(self.client.post(url, {**data, **uploads}).status_code, 302)
            brand = Branding.objects.get(channel=self.source)
            data.update({"branding-INITIAL_FORMS": 1, "branding-0-id": brand.pk})
            page = self.client.get(url)
            for name in slots:
                self.assertContains(page, f"branding-0-{name}-clear")
                self.assertEqual(getattr(brand, name).read(), self.animation(color) if name in Branding.GIF_FILTERS else still)
        self.assertEqual(self.client.post(url, {**data, **{f"branding-0-{n}-clear": "on" for n in slots}}).status_code, 302)
        brand.refresh_from_db()
        self.assertFalse(any(getattr(brand, n) for n in slots))

    def test_sticker_block_checks_only_stickers_and_precedes_caption_only(self):
        data = png(Image.new("RGB", (60, 60), "red"))
        brand = Branding.objects.create(channel=self.source, ad_sticker_3=ContentFile(data, "ad.png"))
        msg = IncomingMessage("eitaa", "news", "channel", "41", text="خبر", media_type=MediaType.PHOTO,
                              media_file_id="public", source_mode="eitaa_public", media_file_name="photo.jpg")
        api = Mock(caption_limit=1024, text_limit=4096)
        api.send_media.return_value = SentMessage("1")
        with (patch("pipeline.steps.publish.get_client", return_value=api),
              patch("platforms.eitaa.public_preview.download_media", return_value=data)):
            self.assertTrue(publish(Context(self.rule, msg)).has_media)
            msg.media_file_name = "sticker.webp"
            brand.caption_photo_2 = ContentFile(data, "keep-text.png")
            brand.save()
            for self.rule.mode in ("all", "clean_text"):
                with self.assertRaisesRegex(Skip, "ad_sticker"):
                    publish(Context(self.rule, msg))
            api.send_text.assert_not_called()
            api.send_media.assert_called_once()
            brand.ad_sticker_3 = None
            brand.save()
            self.rule.mode = "all"
            publish(Context(self.rule, msg))
            api.send_text.assert_called_once_with(self.destination.external_id, "خبر")

    def test_reference_fields_and_validation(self):
        from bots.admin import BrandingForm
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(get_user_model().objects.create_superuser("media-admin"))
        page = self.client.get(reverse("admin:bots_channel_change", args=[self.source.pk]))
        for field in Branding.PHOTO_FILTERS + Branding.GIF_FILTERS:
            self.assertContains(page, field)
        data = {"channel": self.source.pk, "logo_position": "br"}
        photo = png(Image.new("RGB", (64, 64), "red"))
        bad = BrandingForm(data, {"caption_gif_1": SimpleUploadedFile("logo.png", photo)})
        self.assertIn("caption_gif_1", bad.errors)
        form = BrandingForm(data, {"caption_gif_2": SimpleUploadedFile("logo.gif", self.animation()),
                                   "caption_photo_1": SimpleUploadedFile("logo.png", photo)})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().caption_gif_2.read(), self.animation())

    def test_mixed_album_filters_whole_files_in_order(self):
        logo = Image.new("RGB", (96, 96), "red")
        Branding.objects.create(channel=self.source, caption_photo_2=ContentFile(png(logo), "logo.png"),
                                caption_gif_1=ContentFile(self.animation(), "logo.gif"))
        news = Image.new("RGB", (512, 512), "white")
        news.paste(logo)
        jpeg = BytesIO()
        logo.resize((128, 128)).save(jpeg, "JPEG")
        files = {"first": jpeg.getvalue(), "news": png(news), "clip": b"ordinary video",
                 "last": self.animation()}
        msg = IncomingMessage("telegram", "-1001", "channel", "7", text="خبر", media_type=MediaType.PHOTO,
                              album=[{"media_type": mt, "file_id": key} for mt, key in
                                     zip(["photo", "photo", "video", "animation"], files)])
        api = Mock(can_album=True, caption_limit=1024, text_limit=4096)
        api.download_file_to.side_effect = lambda key, out: out.write(files[key])
        api.send_album.return_value = [SentMessage("1"), SentMessage("2")]
        ctx = Context(self.rule, msg)
        with patch("pipeline.steps.publish.get_client", return_value=api):
            publish(ctx)
            self.assertEqual([x["image"] for x in ctx.logo_matches], [1, 4])
            self.assertEqual([it.file for it in api.send_album.call_args.args[1]], ["news", "clip"])
            self.assertEqual(api.send_album.call_args.args[2], "خبر")
            msg.album = [msg.album[0], msg.album[-1]]
            self.assertFalse(publish(Context(self.rule, msg)).has_media)
            api.send_text.assert_called_once_with("-1002", "خبر")
            with self.assertRaisesRegex(Skip, "logo_only"):
                publish(Context(self.rule, msg, has_body=False))
            api.send_media.assert_not_called()

    def test_video_survives_unavailable_opencv(self):
        import sys
        Branding.objects.create(channel=self.source, caption_gif_1=ContentFile(self.animation(), "logo.gif"))
        msg = IncomingMessage("eitaa", "news", "channel", "45", source_mode="eitaa_public")
        ctx = Context(self.rule, msg)
        data = b"0000ftypisom"
        with (patch.dict(sys.modules, {"cv2": None}),
              patch("platforms.eitaa.public_preview.download_media", return_value=data),
              self.assertLogs("intelligence.caption_media", level="ERROR")):
            self.assertEqual(prepare_item(ctx, Mock(), MediaType.VIDEO, "video"), data)

    def test_animation_checks_later_frames_and_transcoded_mp4(self):
        import tempfile
        import cv2
        import numpy as np
        from intelligence.caption_media import matching_filter

        brand = Branding.objects.create(channel=self.source, caption_gif_2=ContentFile(self.animation(), "logo.gif"))
        ctx = Context(self.rule, IncomingMessage("telegram", "-1001", "channel", "8"))
        self.assertIsNone(matching_filter(ctx, brand, self.animation("green")))
        with tempfile.TemporaryDirectory() as folder:
            path = folder + "/logo.mp4"
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 64))
            try:
                for i in range(10):
                    writer.write(np.full((64, 64, 3), (0, 0, 255) if i < 5 else (255, 0, 0), np.uint8))
            finally:
                writer.release()
            with open(path, "rb") as stream:
                self.assertEqual(matching_filter(ctx, brand, stream.read()), {"slot": 2, "removed_file": "gif"})

    def test_eitaa_video_download_failure_never_publishes_partial_post(self):
        self.source.source_mode = self.source.SourceMode.EITAA_PUBLIC
        self.source.save(update_fields=["source_mode"])
        msg = IncomingMessage("eitaa", "news", "channel", "44", chat_username="news",
                              text="خبر\n\nhttps://eitaa.com/news/44", media_type=MediaType.VIDEO,
                              media_file_id="https://eitaa.com/download_missing", source_mode="eitaa_public")
        client = Mock(caption_limit=1024, text_limit=4096)
        with (patch("pipeline.steps.publish.get_client", return_value=client),
              patch("platforms.eitaa.public_preview.download_media", side_effect=OSError("app-only"))):
            with self.assertRaises(OSError):
                publish(Context(self.rule, msg))
        client.send_text.assert_not_called()

    def test_full_banner_wins_over_higher_scoring_emblem(self):
        from intelligence.logos import replace_logos
        photo = Image.new("RGB", (240, 100), "white")
        ImageDraw.Draw(photo).rectangle((20, 30, 219, 69), fill="black")
        matches = [{"slot": 1, "score": .95, "box": [20, 30, 40, 40]},
                   {"slot": 2, "score": .92, "box": [20, 30, 200, 40]}]
        logos = {1: Image.new("RGBA", (40, 40), "blue"), 2: Image.new("RGBA", (40, 40), "red")}
        self.assertTrue(replace_logos(photo, logos, matches))
        self.assertEqual(photo.getpixel((120, 50)), (255, 0, 0))
        self.assertGreater(photo.getpixel((190, 50))[0], 230)

    def test_public_sticker_sent_as_webp_instead_of_link(self):
        from platforms.eitaa.external import EitaaClient
        from platforms.eitaa.public_preview import parse_preview
        html = """
        <div class="etme_channel_history"><div class="etme_widget_message" data-post="news/13">
          <div class="etme_widget_message_date"><time datetime="2026-01-01T10:00:00Z"></time></div>
          <a class="etme_widget_message_sticker_wrap"><i style="background-image:url('/download_ab')"></i></a>
        </div></div>"""
        _, [(_, msg)] = parse_preview(html, "news")
        self.assertEqual(msg.media_file_id, "https://eitaa.com/download_ab")
        client = EitaaClient("test")
        data = b"RIFF1234WEBP"
        with (patch("pipeline.steps.publish.get_client", return_value=client),
              patch("platforms.eitaa.public_preview.download_media", return_value=data),
              patch.object(client, "_call", return_value={"message_id": 1}) as call):
            self.assertTrue(publish(Context(self.rule, msg)).has_media)
        call.assert_called_once_with("sendFile", {"chat_id": "-1002", "caption": ""},
                                     files={"file": ("sticker.webp", data, "image/webp")})

    def test_eitaa_filtered_first_photo_keeps_only_caption(self):
        from platforms.eitaa.external import EitaaClient
        self.rule.destination.bot.platform = "eitaa"
        photo = png(Image.new("RGB", (80, 60), "red"))
        Branding.objects.create(channel=self.source, caption_photo_1=ContentFile(photo, "banner.png"))
        msg = IncomingMessage("eitaa", "news", "channel", "14", text="خبر", source_mode="eitaa_public",
                              media_type=MediaType.PHOTO, album=[dict(media_type="photo", file_id="a"),
                                                               dict(media_type="video", file_id="b")])
        with (patch("platforms.eitaa.public_preview.download_media",
                    side_effect=lambda url, output: output.write(photo)) as fetch,
              patch.object(EitaaClient, "_call", return_value={"message_id": 1}) as send):
            result = publish(Context(self.rule, msg))
        self.assertFalse(result.has_media)
        fetch.assert_called_once()
        send.assert_called_once_with("sendMessage", {"chat_id": self.destination.external_id, "text": "خبر"})

    def test_eitaa_mixed_public_post_through_sendfile(self):
        from platforms.eitaa.external import EitaaClient
        from platforms.eitaa.public_preview import parse_preview
        self.rule.destination.bot.platform = "eitaa"
        html = """
        <div class="etme_channel_history"><div class="etme_widget_message" data-post="news/13">
          <div class="etme_widget_message_date"><time datetime="2026-01-01T10:00:00Z"></time></div>
          <div class="etme_widget_message_text">خبر</div>
          <video><source src="/download_aa"></video>
          <div class="etme_widget_message_gif_wrap"><img data-src="/download_bb"></div>
          <div class="etme_widget_message_photo_wrap"><img src="/download_cc"></div>
          <div class="etme_widget_message_video_player not_supported"></div>
        </div></div>"""
        _, [(_, msg)] = parse_preview(html, "news")
        self.assertEqual(msg.text, "خبر")
        Branding.objects.create(channel=self.source, caption_gif_1=ContentFile(self.animation(), "logo.gif"))
        uploads = []

        def download(url, output):
            output.write(self.animation() if url.endswith("bb") else url[-2:].encode())

        def post(url, data, files):
            uploads.append((url.split("/")[-1], data["caption"], files["file"][1].read()))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

        with (patch("pipeline.steps.publish.get_client", return_value=EitaaClient("test")),
              patch("platforms.eitaa.public_preview.download_media", side_effect=download) as fetch,
              patch("platforms.eitaa.external._http.post", side_effect=post)):
            result = publish(Context(self.rule, msg))
        self.assertFalse(result.is_split)
        fetch.assert_called_once()
        self.assertEqual(uploads, [("sendFile", "خبر", b"aa")])

    def test_eitaa_missing_video_does_not_send_signature_or_source_link(self):
        from .runner import format_for_destination
        from routing.models import SignaturePattern
        SignaturePattern.objects.create(source=self.source, pattern="امضای قدیمی")
        self.rule.replace_signature = True
        self.rule.prefix, self.rule.suffix = "بالا", "پایین"
        for file_id in (None, "https://eitaa.com/download_abc"):
            msg = IncomingMessage("eitaa", "news", "channel", "152071", text="خبر\nامضای قدیمی",
                                  media_type=MediaType.VIDEO, media_file_id=file_id, source_mode="eitaa_public")
            ctx = Context(self.rule, msg)
            analyze_text(ctx)
            format_for_destination(ctx)
            api = Mock(text_limit=4096)
            with (patch("pipeline.steps.publish.get_client", return_value=api),
                  patch("platforms.eitaa.public_preview.download_media", side_effect=OSError()) as download):
                with self.assertRaises(OSError if file_id else Skip):
                    publish(ctx)
            self.assertEqual(download.call_count, int(bool(file_id)))
            api.send_text.assert_not_called()
            api.send_media.assert_not_called()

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

    def test_white_padded_banner_matches_artwork_not_a_horizontal_stripe(self):
        from intelligence.logos import find_logos
        banner = Image.new("RGB", (160, 40), "black")
        draw = ImageDraw.Draw(banner)
        draw.ellipse((4, 4, 36, 36), fill="yellow")
        draw.text((50, 12), "NEWS", fill="white")
        canvas = Image.new("RGB", (160, 160), "white")
        canvas.paste(banner, (0, 60))
        brand = Branding.objects.create(channel=self.source, logo=ContentFile(png(canvas), "ref.png"))
        photo = Image.new("RGB", (480, 320), "lightgray")
        ImageDraw.Draw(photo).rectangle((0, 40, 480, 60), fill="black")
        self.assertEqual(find_logos(png(photo), brand.logo_references()), [])
        photo.paste(banner, (185, 140))
        self.assertEqual(find_logos(png(photo), brand.logo_references())[0]["box"], [185, 140, 160, 40])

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

    def test_four_numbered_logos_match_by_slot_even_with_empty_destination(self):
        colors = [(220, 30, 50), (20, 195, 60), (40, 50, 220), (225, 175, 10)]
        background = (182, 180, 181)
        photo = Image.new("RGB", (340, 180), background)
        src, dst = {}, {}
        for i, field in enumerate(Branding.LOGO_FIELDS):
            ref = Image.new("RGB", (56, 56), "#242424")
            x, y = 6 + 25 * (i % 2), 6 + 25 * (i // 2)
            ImageDraw.Draw(ref).ellipse((x, y, x + 17, y + 17), fill="white")
            photo.paste(ref, (20 + i * 80, 60))
            src[field] = ContentFile(png(ref), f"source-{i}.png")
            dst[field] = ContentFile(png(Image.new("RGB", ref.size, colors[i])), f"dest-{i}.png")
        Branding.objects.create(channel=self.source, **src)
        Branding.objects.create(channel=self.destination, **dst)
        rule = CopyRule.objects.select_related("source__branding", "destination__branding").get(pk=self.rule.pk)
        rule.logo_action = CopyRule.LogoAction.REPLACE
        msg = IncomingMessage("eitaa", "news", "channel", "12", media_type=MediaType.PHOTO, source_mode="eitaa_public")

        def check(expected):
            rule.full_clean()
            ctx = Context(rule, msg)
            with patch("platforms.eitaa.public_preview.download_media", return_value=png(photo)):
                data = prepare_item(ctx, Mock(), MediaType.PHOTO, "photo")
            with Image.open(BytesIO(data)) as result:
                for i, color in enumerate(expected):
                    for actual, target in zip(result.getpixel((48 + i * 80, 88)), color):
                        self.assertAlmostEqual(actual, target, delta=12)
            self.assertEqual([m["slot"] for m in ctx.logo_matches], [1, 2, 3, 4])
            return MessageLog(logo_matches=ctx.logo_matches).logo_report()

        check(colors)
        rule.destination.branding.logo = None
        rule.destination.branding.logo_3 = None
        report = check([background, colors[1], background, colors[3]])
        self.assertIn("لوگوی 3 مبدأ پاک شد", report)
        self.assertIn("با لوگوی 4 مقصد جایگزین شد", report)
        rule.destination.branding.apply_logo = True
        rule.logo_action = CopyRule.LogoAction.DEFAULT
        check([background, colors[1], background, colors[3]])
        rule.logo_action = CopyRule.LogoAction.REMOVE
        check([background] * 4)

    def test_compressed_banner_refines_position_and_ignores_unmatched_photo(self):
        from intelligence.logos import find_logos

        ref = Image.new("RGB", (640, 234), "#172844")
        draw = ImageDraw.Draw(ref)
        draw.ellipse((20, 16, 220, 216), fill="white")
        for x in range(252, 605, 24):
            draw.rectangle((x, 45, x + 10, 168), fill="#ececec")
        brand = Branding.objects.create(channel=self.source, logo_4=ContentFile(png(ref), "banner.png"))
        photo = Image.new("RGB", (610, 145), "#c6d2ce")
        photo.paste(ref.resize((260, 95), Image.Resampling.LANCZOS), (25, 19))
        buf = BytesIO()
        photo.save(buf, "JPEG", quality=81)
        match, = find_logos(buf.getvalue(), brand.logo_references())
        self.assertEqual(match["slot"], 4)
        self.assertEqual(match["box"], [25, 19, 260, 95])

        self.rule.logo_action = CopyRule.LogoAction.REPLACE
        self.rule.full_clean()
        raw = png(Image.new("RGB", (350, 220), "lightblue"))
        msg = IncomingMessage("eitaa", "news", "channel", "17", media_type=MediaType.PHOTO, source_mode="eitaa_public")
        with patch("platforms.eitaa.public_preview.download_media", return_value=raw):
            self.assertEqual(prepare_item(Context(self.rule, msg), Mock(), MediaType.PHOTO, "test"), raw)

    def test_translucent_logo_removal_preserves_transparent_corners(self):
        ref = Image.new("RGBA", (80, 80))
        draw = ImageDraw.Draw(ref)
        draw.ellipse((0, 0, 79, 79), fill=(0, 0, 0, 105))
        draw.rectangle((24, 20, 47, 58), fill=(255, 255, 255, 105))
        photo = Image.new("RGB", (260, 190), "#aaaaaa")
        ImageDraw.Draw(photo).rectangle((64, 48, 73, 57), fill="#0000ff")
        photo.paste(ref, (64, 48), ref)
        Branding.objects.create(channel=self.source, logo_4=ContentFile(png(ref), "watermark.png"))
        Branding.objects.create(channel=self.destination, logo=ContentFile(png(ref), "unrelated.png"))
        self.rule.logo_action = CopyRule.LogoAction.REPLACE
        self.rule.full_clean()
        msg = IncomingMessage("eitaa", "news", "channel", "12", media_type=MediaType.PHOTO, source_mode="eitaa_public")
        ctx = Context(self.rule, msg)
        with patch("platforms.eitaa.public_preview.download_media", return_value=png(photo)):
            data = prepare_item(ctx, Mock(), MediaType.PHOTO, "photo")
        self.assertEqual([(m["slot"], m["action"]) for m in ctx.logo_matches], [(4, "removed")])
        with Image.open(BytesIO(data)) as result:
            red, _, blue = result.getpixel((68, 52))
            self.assertGreater(blue - red, 150)
            self.assertAlmostEqual(result.getpixel((101, 88))[0], 170, delta=18)

    def test_customer_can_delete_channels_with_logs_only_through_own_cascade(self):
        call_command("setup_groups", verbosity=0)
        user = self.source.owner
        user.is_staff = True
        user.save()
        user.groups.add(Group.objects.get(name="customers"))
        self.client.force_login(user)
        other = get_user_model().objects.create_user("other")
        bot = Bot.objects.create(owner=other, platform="telegram", name="Other", token="test")
        foreign = Channel.objects.create(bot=bot, title="Private", external_id="-999")
        log = self.rule.logs.create(source_message_id="1", status="copied")
        self.assertEqual(self.client.get(reverse("admin:routing_messagelog_delete", args=[log.pk])).status_code, 403)
        url = reverse("admin:bots_channel_changelist")
        data = {"action": "delete_selected", "_selected_action": [self.source.pk, foreign.pk]}
        confirm = self.client.post(url, data)
        self.assertFalse(confirm.context["perms_lacking"])
        self.assertTrue(MessageLog.objects.filter(pk=log.pk).exists())
        self.assertEqual(self.client.post(url, {**data, "post": "yes"}).status_code, 302)
        self.assertFalse(MessageLog.objects.filter(pk=log.pk).exists())
        self.assertTrue(Channel.objects.filter(pk=foreign.pk).exists())
        self.assertTrue(Channel.objects.filter(pk=self.destination.pk).exists())

    def test_public_source_validation(self):
        from bots.public_sources import validate_preview
        from platforms.base import PlatformError
        with patch("bots.public_sources.read_eitaa") as read:
            for address in ("https://rubika.ir/newstimer_ir", "https://ble.ir/news",
                            "https://eitaa.com/news/123", "https://eitaa.com.evil.test/news"):
                with self.assertRaises(ValidationError):
                    validate_preview("eitaa_public", address)
            read.assert_not_called()
            self.assertEqual(validate_preview("eitaa_public", "https://eitaa.com/News/?x=1"), "@news")
            read.side_effect = PlatformError("timeout", code=502)
            with self.assertRaisesRegex(ValidationError, "دوباره"):
                validate_preview("eitaa_public", "@news")
        with patch("bots.public_sources.read_bale") as read:
            self.assertEqual(validate_preview("bale_public", "https://ble.ir/s/News"), "@news")
            read.assert_called_once()

    def test_public_source_admin_saves_watch_setting_and_owner_scoped_ad_keyword(self):
        from platforms.base import PlatformError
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
        with patch("bots.public_sources.read_eitaa", side_effect=PlatformError("contact", code=404)):
            response = self.client.post(reverse("admin:bots_channel_add"), data)
            self.assertContains(response, "قابل خواندن نیست")
            self.assertFalse(bot.channels.exists())
        with patch("bots.public_sources.read_eitaa"):
            response = self.client.post(reverse("admin:bots_channel_add"), data)
        self.assertRedirects(response, reverse("admin:bots_channel_changelist"))
        channel = bot.channels.get()
        self.assertIsNotNone(channel.watch_started_at)
        self.assertContains(self.client.get(reverse("admin:bots_channel_changelist")), "بدون مقصد")
        self.source.delete()
        add = reverse("admin:routing_copyrule_add")
        response = self.client.get(add, {"source": channel.pk})
        self.assertEqual(response.context["adminform"].form.initial["destination"], self.destination.pk)
        response = self.client.post(add, {"source": channel.pk, "destination": self.destination.pk,
            "mode": "clean_text", "is_active": "on", "logo_action": "default",
            "dedup_policy": "ask", "dedup_window_days": 7, "dedup_threshold": 0.8})
        self.assertEqual(response.status_code, 302)
        self.assertGreater(Channel.objects.get(pk=channel.pk).watch_started_at, channel.watch_started_at)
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
        with patch("bots.public_sources.read_eitaa", side_effect=PlatformError("contact", code=404)):
            self.client.post(reverse("admin:bots_channel_changelist"),
                             {"action": "start_watching", "_selected_action": [channel.pk]})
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
