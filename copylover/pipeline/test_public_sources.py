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
from pipeline.management.commands.watch_telegram_channels import poll_channel
from pipeline.models import TelegramReadCursor
from pipeline.tasks import analyze_message, process_update, publish_message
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

    def test_telegram_skips_backlog_and_ignores_protected_posts(self):
        peer = SimpleNamespace(id=12, broadcast=True, left=False, username="tg_news", noforwards=False)
        client = Mock(get_entity=AsyncMock(return_value=peer),
                      get_messages=AsyncMock(return_value=[SimpleNamespace(id=7)]))
        post = SimpleNamespace(id=8, peer_id=SimpleNamespace(channel_id=12), media=None, message="Public post")
        protected = SimpleNamespace(id=9, media=None, noforwards=True)

        async def new_posts(*args, **kwargs):
            yield post
            yield protected

        client.iter_messages.side_effect = new_posts
        with patch("pipeline.tasks.analyze_message.delay") as enqueue:
            async_to_sync(poll_channel)(client, self.telegram_source)
            enqueue.assert_not_called()
            async_to_sync(poll_channel)(client, self.telegram_source)
            client.iter_messages.assert_called_once_with(peer, min_id=7, reverse=True, limit=100)
            enqueue.assert_called_once()
            rule_id, data = enqueue.call_args.args

        self.assertEqual((rule_id, data["message_id"], data["source_mode"]),
                         (self.telegram_rule.pk, "8", Channel.SourceMode.TELEGRAM_ACCOUNT))
        self.assertEqual(TelegramReadCursor.objects.get(channel=self.telegram_source).last_message_id, 9)

        peer.left = True
        with self.assertRaises(PlatformError):
            async_to_sync(poll_channel)(client, self.telegram_source)

    def test_public_sources_bypass_llm_and_embedding_analysis(self):
        message = IncomingMessage(
            "telegram", "12", "channel", "10",
            text="A public channel post with enough text for embedding.\nAnother line to check.",
            source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT,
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
        message = IncomingMessage(
            "telegram", "12", "channel", "10",
            text="Caption", media_type=MediaType.PHOTO, media_file_id="10",
            source_mode=Channel.SourceMode.TELEGRAM_ACCOUNT,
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
