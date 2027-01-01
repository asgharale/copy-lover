from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from asgiref.sync import async_to_sync
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from bots.models import Bot, Channel
from bots.public_sources import validate_preview
from pipeline.context import Context
from pipeline.management.commands.watch_public_channels import poll_rubika
from pipeline.models import PublicReadCursor
from pipeline.steps.publish import publish
from platforms.base import MediaType, PlatformError, SentMessage
from platforms.rubika import account
from routing.models import CopyRule


@override_settings(FERNET_KEY=Fernet.generate_key().decode(), RUBIKA_READER_SESSION_FILE="")
class RubikaTests(TestCase):
    def setUp(self):
        bot = Bot.objects.create(owner=get_user_model().objects.create_user("customer"),
                                 platform="eitaa", name="Eitaa", token="test")
        self.src = Channel.objects.create(bot=bot, title="Timer", external_id="@newstimer_ir",
                                          source_mode="rubika_account")
        dst = Channel.objects.create(bot=bot, title="Test", external_id="@mohrmf")
        self.rule = CopyRule.objects.create(source=self.src, destination=dst)
        self.now = timezone.now().replace(microsecond=0)
        self.post = dict(message_id="123", time=str(int(self.now.timestamp())), type="Text", text="خبر ✅")

    def test_public_only(self):
        with self.assertRaises(PlatformError):
            account.read_preview(None, self.src.external_id)
        self.src.full_clean()
        self.rule.full_clean()
        with patch.object(account, "read_preview") as read:
            self.assertEqual(validate_preview("rubika_account", "https://rubika.ir/Newstimer_ir"), "@newstimer_ir")
            read.assert_called_once_with(None, "@newstimer_ir")
        client = AsyncMock()
        for data in ({"user": {}}, {"channel": {"channel_guid": "c1", "username": "other"}},
                     {"channel": {"channel_guid": "c1", "can_forward": False}}):
            client.get_object_by_username.return_value = SimpleNamespace(original_update=data)
            with self.assertRaises(PlatformError):
                async_to_sync(account.resolve)(client, "@newstimer_ir")
        client.get_channel_info.assert_not_called()

    def test_check_enable_and_poll_new_only(self):
        old = account.incoming("newstimer_ir", "c1", self.post, None)
        new = account.incoming("newstimer_ir", "c1", dict(self.post, message_id="124",
                               time=int((self.now + timedelta(minutes=1)).timestamp())), None)
        with patch.object(account, "read_preview", return_value=("c1", [old])):
            call_command("rubika_reader", "--check", str(self.src.pk), stdout=StringIO())
            self.src.refresh_from_db()
            self.assertIsNone(self.src.watch_started_at)
            call_command("rubika_reader", "--enable", str(self.src.pk), stdout=StringIO())
        with patch("pipeline.management.commands.watch_public_channels.read_preview",
                   return_value=("c1", [old, new])), patch("pipeline.public_watch.queue_channel_message") as queue:
            poll_rubika(None, self.src)
            poll_rubika(None, self.src)
            queue.assert_called_once()
            self.assertEqual(queue.call_args.args[1].message_id, "124")
            self.assertEqual(queue.call_args.args[1].text, "خبر ✅")

    def test_known_channel_avoids_username_search_but_checks_identity(self):
        PublicReadCursor.objects.create(channel=self.src, peer_id="c1", last_post_at=self.now,
                                        watch_started_at=self.now)
        with patch.object(account, "history", new=AsyncMock(return_value=("c1", []))) as history:
            account.read_preview(None, "@newstimer_ir")
            history.assert_awaited_once_with("@newstimer_ir", None, "c1")
        api = AsyncMock()
        channel = {"channel_guid": "c1", "username": "NEWSTiMER_iR"}
        api.get_channel_info.return_value = SimpleNamespace(original_update={"channel": channel})
        self.assertEqual(async_to_sync(account.resolve)(api, "@newstimer_ir", "c1"), ("c1", None))
        for change in ({"username": "wrong"}, {"username": ""}, {"is_protected": True}):
            with patch.dict(channel, change), self.assertRaises(PlatformError):
                async_to_sync(account.resolve)(api, "@newstimer_ir", "c1")
        api.get_object_by_username.assert_not_awaited()

    def test_rate_limit_stops_further_requests_and_shows_persian_warning(self):
        class TooRequests(Exception):
            pass

        self.addCleanup(cache.delete, account.COOLDOWN)
        with patch.object(account, "history", new=AsyncMock(side_effect=TooRequests)) as history:
            for _ in range(2):
                with self.assertRaisesRegex(PlatformError, "محدود") as exc:
                    account.read_preview(None, self.src.external_id)
                self.assertEqual(exc.exception.code, 429)
            history.assert_awaited_once()

    def test_filtered_posts(self):
        self.assertIsNone(account.incoming("news", "c1", self.post, self.now))
        for changed in ({"is_edited": True}, {"is_content_protected": True}, {"object_guid": "c2"}):
            self.assertIsNone(account.incoming("news", "c1", {**self.post, **changed}, None))

    def test_video_uses_file_and_caption(self):
        row = dict(self.post, type="FileInline", file_inline={"type": "Video", "size": 4})
        _, msg = account.incoming("newstimer_ir", "c1", row, None)
        self.assertEqual(msg.media_type, MediaType.VIDEO)
        api = Mock(caption_limit=1024)

        def upload(chat, kind, stream, caption, filename):
            self.assertEqual((chat, kind, stream.read(), caption, filename),
                             ("@mohrmf", "video", b"test", "خبر ✅", "video.mp4"))
            return SentMessage("1234")

        def download(handle, guid, mid, kind, output):
            self.assertEqual((handle, guid, mid), ("@newstimer_ir", "c1", "123"))
            output.write(b"test")

        api.send_media.side_effect = upload
        with patch.object(account, "download_media", side_effect=download), patch(
                "pipeline.steps.publish.get_client", return_value=api):
            self.assertTrue(publish(Context(self.rule, msg)).has_media)
            self.rule.mode = "clean_text"
            api.text_limit = 4096
            publish(Context(self.rule, msg))
            api.send_text.assert_called_once_with("@mohrmf", "خبر ✅")
