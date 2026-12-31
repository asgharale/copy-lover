from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import ChatIdentity
from bots.models import Bot, Channel
from pipeline.management.commands.watch_bale_channels import poll_channel as poll_bale
from pipeline.management.commands.watch_eitaa_channels import poll_channel as poll_eitaa
from pipeline.management.commands.watch_telegram_channels import poll_channel as poll_telegram
from pipeline.models import TelegramReadCursor
from pipeline.tasks import analyze_message, process_update, publish_message
from platforms.bale.public_preview import parse_preview
from platforms.eitaa.public_preview import parse_preview as parse_eitaa
from platforms.base import IncomingMessage, MediaType, PlatformError, SentMessage
from routing.models import CopyRule, MessageLog


@override_settings(FERNET_KEY=Fernet.generate_key().decode())
class PublicSourceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = get_user_model().objects.create_user("owner", is_staff=True)
        cls.bale_bot = Bot.objects.create(owner=owner, platform="bale", name="Bale", token="test")
        telegram_bot = Bot.objects.create(owner=owner, platform="telegram", name="Telegram", token="test")
        cls.bale_source = Channel.objects.create(bot=cls.bale_bot, title="Bale news", external_id="@bale_news",
                                                 source_mode=Channel.SourceMode.BALE_FORWARD)
        cls.telegram_source = Channel.objects.create(bot=telegram_bot, title="Telegram news", external_id="@tg_news",
                                                     source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT)
        destination = Channel.objects.create(bot=cls.bale_bot, title="Dest", external_id="-1001")
        cls.bale_rule = CopyRule.objects.create(source=cls.bale_source, destination=destination)
        cls.telegram_rule = CopyRule.objects.create(source=cls.telegram_source, destination=destination)
        ChatIdentity.objects.create(user=owner, platform="bale", chat_id="55", verified_at=timezone.now())

    def setUp(self):
        cache.clear()

    def start_telegram(self):
        self.telegram_source.set_watching(True)
        self.telegram_source.refresh_from_db()
        return self.telegram_source.watch_started_at

    def test_bale_forward_uses_original_post_only_from_the_verified_owner(self):
        payload = {"message": {
            "chat": {"id": 66, "type": "private"},
            "from": {"id": 66},
            "message_id": 100,
            "forward_from_chat": {"id": -123, "type": "channel", "username": "Bale_News"},
            "forward_from_message_id": 9,
            "text": "Public post",
        }}
        with patch("pipeline.tasks.analyze_message.delay") as enqueue:
            process_update(self.bale_bot.pk, payload)
            enqueue.assert_not_called()
            payload["message"]["chat"]["id"] = 55
            payload["message"]["from"]["id"] = 55
            process_update(self.bale_bot.pk, payload)
            process_update(self.bale_bot.pk, payload)
            enqueue.assert_called_once()
            rule_id, data = enqueue.call_args.args
        self.assertEqual(rule_id, self.bale_rule.pk)
        self.assertEqual((data["chat_id"], data["message_id"], data["source_mode"]),
                         ("-123", "9", Channel.SourceMode.BALE_FORWARD))

    def test_telegram_only_checks_requested_sources_and_skips_older_and_protected_posts(self):
        peer = SimpleNamespace(id=12, broadcast=True, left=False, username="tg_news", noforwards=False)
        client = Mock(get_entity=AsyncMock(return_value=peer))
        async_to_sync(poll_telegram)(client, self.telegram_source)
        client.get_entity.assert_not_awaited()
        started = self.start_telegram()
        old_post = SimpleNamespace(id=7, date=started - timedelta(seconds=1))
        post = SimpleNamespace(id=8, date=started + timedelta(seconds=1),
                               peer_id=SimpleNamespace(channel_id=12), media=None, message="Public post")
        protected = SimpleNamespace(id=9, date=started + timedelta(seconds=2), media=None, noforwards=True)

        async def new_posts(*args, **kwargs):
            yield old_post
            yield post
            yield protected

        client.iter_messages.side_effect = new_posts
        with patch("pipeline.tasks.analyze_message.delay") as enqueue:
            async_to_sync(poll_telegram)(client, self.telegram_source)
            client.iter_messages.assert_called_once_with(peer, offset_date=started, reverse=True, limit=100)
            enqueue.assert_called_once()
            rule_id, data = enqueue.call_args.args

        self.assertEqual((rule_id, data["message_id"], data["source_mode"]),
                         (self.telegram_rule.pk, "8", Channel.SourceMode.TELEGRAM_ACCOUNT))
        self.assertEqual(TelegramReadCursor.objects.get(channel=self.telegram_source).last_message_id, 9)

        peer.left = True
        with self.assertRaises(PlatformError):
            async_to_sync(poll_telegram)(client, self.telegram_source)

    def test_public_sources_bypass_llm_and_embedding_analysis(self):
        started = self.start_telegram()
        message = IncomingMessage(
            "telegram", "12", "channel", "10",
            text="A public channel post with enough text for embedding.\nAnother line to check.",
            source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT,
            watch_started_at=started.isoformat(), published_at=(started + timedelta(seconds=1)).isoformat(),
        )
        with (patch("pipeline.tasks.dedup_step.run") as dedup,
              patch("pipeline.context.Context.get_fp") as get_fp,
              patch("intelligence.signatures.strip_signatures") as learned_signatures,
              patch("pipeline.tasks.publish_message.delay") as publish):
            analyze_message(self.telegram_rule.pk, message.to_dict())
            dedup.assert_not_called()
            get_fp.assert_not_called()
            learned_signatures.assert_not_called()
            publish.assert_called_once()

    def test_telegram_media_downloads_through_the_account_and_sends_through_the_bot(self):
        started = self.start_telegram()
        message = IncomingMessage(
            "telegram", "12", "channel", "10",
            text="Caption", media_type=MediaType.PHOTO, media_file_id="10",
            source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT,
            watch_started_at=started.isoformat(), published_at=(started + timedelta(seconds=1)).isoformat(),
        )
        log = MessageLog.objects.create(rule=self.telegram_rule, source_message_id=message.message_id,
                                        status=MessageLog.Status.PENDING, source_mode=message.source_mode)
        bot_api = Mock(caption_limit=1024, send_media=Mock(return_value=SentMessage("35")))
        with (patch("platforms.telegram.account.download_media", new_callable=AsyncMock) as download,
              patch("pipeline.steps.publish.get_client", return_value=bot_api)):
            download.return_value = b"test photo"
            publish_message(log.pk, message.to_dict(), message.text)

        download.assert_awaited_once_with("@tg_news", "12", "10")
        bot_api.send_media.assert_called_once_with("-1001", MediaType.PHOTO, b"test photo", "Caption", filename=None)
        log.refresh_from_db()
        self.assertEqual(log.dest_message_id, "35")

    def test_bale_watcher_starts_on_request_and_drops_posts_from_stopped_watch(self):
        channel = self.bale_source
        channel.source_mode = Channel.SourceMode.BALE_PUBLIC
        channel.save(update_fields=["source_mode"])
        client = Mock()
        with patch("pipeline.management.commands.watch_bale_channels.read_preview") as read:
            poll_bale(client, channel)
            read.assert_not_called()

        channel.set_watching(True)
        channel.refresh_from_db()
        started = channel.watch_started_at
        before, after = started - timedelta(seconds=1), started + timedelta(seconds=1)
        posts = [
            (date, IncomingMessage("bale", "12", "channel", rid, text="Public post",
                                   source_mode=channel.source_mode, published_at=date.isoformat()))
            for date, rid in ((before, "19"), (after, "20"), (after, "21"))
        ]
        with (patch("pipeline.management.commands.watch_bale_channels.read_preview", return_value=("12", posts)),
              patch("pipeline.tasks.analyze_message.delay") as enqueue):
            poll_bale(client, channel)
            poll_bale(client, channel)
            self.assertEqual([call.args[1]["message_id"] for call in enqueue.call_args_list], ["20", "21"])
            queued = enqueue.call_args.args[1]

        channel.set_watching(False)
        with patch("pipeline.tasks.publish_message.delay") as publish:
            analyze_message(self.bale_rule.pk, queued)
            publish.assert_not_called()

        with patch("bots.models.timezone.now", return_value=started + timedelta(seconds=2)):
            channel.set_watching(True)
        with (patch("pipeline.management.commands.watch_bale_channels.read_preview", return_value=("12", posts)),
              patch("pipeline.tasks.analyze_message.delay") as enqueue):
            poll_bale(client, channel)
            enqueue.assert_not_called()

    def test_bale_preview_parses_public_post_ids_timestamps_and_media(self):
        body = "متن آزمایشی"
        preview = {
            "group": {"nick": "bale_news", "isChannel": True, "isPrivate": False, "peer": {"id": 12}},
            "messages": [
                {"rid": "1111111111111111111", "date": 1795440796304, "type": "TEXT",
                 "message": {"textMessage": {"text": "$7"}}},
                {"rid": "42", "date": 1795440797304, "type": "PHOTO",
                 "message": {"documentMessage": {"url": "https://file-cdn4.ble.ir/proxy_download/photo",
                                                  "caption": {"text": "Caption"}}}},
            ],
        }
        data = f':HL["style"]\n7:T{len(body.encode("utf-8")):x},{body}8:{json.dumps(preview)}\n'
        html = f"<script>self.__next_f.push({json.dumps([1, data])})</script>"
        peer, entries = parse_preview(html, "bale_news")
        self.assertEqual(peer, "12")
        self.assertEqual(entries[0][1].message_id, "1111111111111111111")
        self.assertEqual(entries[0][1].text, body)
        self.assertEqual(entries[1][1].media_type, MediaType.PHOTO)
        self.assertEqual(entries[1][1].text, "Caption")
        self.assertEqual(len(parse_preview(html, "bale_news", since=entries[0][0])[1]), 1)

    def test_bale_preview_media_uses_public_download_even_with_the_same_copy_bot(self):
        channel = self.bale_source
        channel.source_mode = Channel.SourceMode.BALE_PUBLIC
        channel.save(update_fields=["source_mode"])
        channel.set_watching(True)
        channel.refresh_from_db()
        started = channel.watch_started_at
        message = IncomingMessage(
            "bale", "12", "channel", "42", text="Caption", media_type=MediaType.PHOTO,
            media_file_id="https://file-cdn4.ble.ir/proxy_download/photo",
            source_mode=channel.source_mode, watch_started_at=started.isoformat(),
            published_at=(started + timedelta(seconds=1)).isoformat(),
        )
        log = MessageLog.objects.create(rule=self.bale_rule, source_message_id=message.message_id,
                                        status=MessageLog.Status.PENDING, source_mode=message.source_mode)
        bot_api = Mock(caption_limit=1024, send_media=Mock(return_value=SentMessage("35")))
        with (patch("platforms.bale.public_preview.download_media", return_value=b"test photo") as download,
              patch("pipeline.steps.publish.get_client", return_value=bot_api)):
            publish_message(log.pk, message.to_dict(), message.text)

        download.assert_called_once_with(message.media_file_id)
        bot_api.send_media.assert_called_once_with("-1001", MediaType.PHOTO, b"test photo", "Caption", filename=None)

    def test_eitaa_checks_only_enabled_sources_and_queues_new_posts_once(self):
        bot = Bot.objects.create(owner=self.bale_bot.owner, platform="eitaa", name="Eitaa", token="test")
        channel = Channel(bot=bot, title="Eitaa news", external_id="@news",
                          source_mode=Channel.SourceMode.EITAA_PUBLIC)
        channel.clean()
        channel.save()
        rule = CopyRule(source=channel, destination=self.bale_rule.destination)
        rule.clean()
        rule.save()
        client = Mock()
        with patch("pipeline.management.commands.watch_eitaa_channels.read_preview") as read:
            poll_eitaa(client, channel)
            read.assert_not_called()
        channel.set_watching(True)
        channel.refresh_from_db()
        started = channel.watch_started_at
        older, newer = started - timedelta(seconds=1), started + timedelta(seconds=1)
        posts = [
            (date, IncomingMessage("eitaa", "news", "channel", rid, text="News",
                                   source_mode="eitaa_public", published_at=date.isoformat()))
            for date, rid in ((older, "41"), (newer, "42"))
        ]
        with (patch("pipeline.management.commands.watch_eitaa_channels.read_preview",
                    return_value=("news", posts)) as read,
              patch("pipeline.tasks.analyze_message.delay") as enqueue):
            poll_eitaa(client, channel)
            poll_eitaa(client, channel)
            read.assert_called_with(client, "@news", since=started)
            enqueue.assert_called_once()
            rule_id, queued = enqueue.call_args.args
        self.assertEqual((rule_id, queued["message_id"]), (rule.pk, "42"))
        channel.set_watching(False)
        with patch("pipeline.tasks.publish_message.delay") as publish:
            analyze_message(rule.pk, queued)
            publish.assert_not_called()

    def test_eitaa_preview_distinguishes_stickers_and_unavailable_videos(self):
        html = """
        <section class="etme_channel_history">
          <div class="etme_widget_message" data-post="news/41">
            <a class="etme_widget_message_date"><time datetime="2026-12-18T10:00:00+00:00"></time></a>
            <div class="etme_widget_message_text">Old</div>
          </div>
          <div class="etme_widget_message" data-post="news/42">
            <a class="etme_widget_message_date"><time datetime="2026-12-18T10:01:00+00:00"></time></a>
            <div class="etme_widget_message_text">Photo<br>Caption</div>
            <a class="etme_widget_message_photo_wrap" style="background-image: url('/download_abc?token=test')"></a>
          </div>
          <div class="etme_widget_message" data-post="news/43">
            <a class="etme_widget_message_date"><time datetime="2026-12-18T10:02:00+00:00"></time></a>
            <a class="etme_widget_message_video_player not_supported open_in_eitaa"></a>
          </div>
          <div class="etme_widget_message" data-post="news/44">
            <a class="etme_widget_message_date"><time datetime="2026-12-18T10:03:00+00:00"></time></a>
            <a class="etme_widget_message_sticker_wrap open_in_eitaa"></a>
            <div class="message_media_not_supported"></div>
          </div>
        </section>"""
        peer, all_posts = parse_eitaa(html, "news")
        self.assertEqual(peer, "news")
        _, posts = parse_eitaa(html, "news", since=all_posts[0][0])
        photo, app_only, sticker = [message for _, message in posts]
        self.assertEqual(photo.text, "Photo\nCaption")
        self.assertEqual(photo.media_file_id, "https://eitaa.com/download_abc?token=test")
        self.assertEqual(app_only.message_id, "43")
        self.assertEqual(app_only.media_type, MediaType.VIDEO)
        self.assertIsNone(app_only.media_file_id)
        self.assertEqual(app_only.text, "")
        self.assertEqual(sticker.media_type, MediaType.UNSUPPORTED)
        self.assertFalse(sticker.text)
