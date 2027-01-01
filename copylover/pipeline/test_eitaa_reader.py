from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from django.test import SimpleTestCase, override_settings

from bots.models import Channel
from platforms.base import IncomingMessage, MediaType, PlatformError
from platforms.eitaa import account
from platforms.eitaa.external import EitaaClient
from platforms.public_http import fetch_public
from routing.models import CopyRule
from .context import Context, Skip
from .steps import filters
from .steps.publish import publish


@override_settings(EITAA_READER_SOURCES={"*"}, EITAA_READER_SESSION_FILE="/reader/session.json")
class EitaaReaderTests(SimpleTestCase):
    def setUp(self):
        self.source = SimpleNamespace(pk=10, external_id="@news", source_mode="eitaa_public", bot_id=1,
                                      SourceMode=Channel.SourceMode)
        dst = SimpleNamespace(bot=SimpleNamespace(platform="eitaa", token="dummy"), external_id="@out")
        self.rule = SimpleNamespace(source=self.source, destination=dst, mode="all", logo_action="default",
                                    LogoAction=CopyRule.LogoAction)
        self.chat = dict(id=45, broadcast=True, username="News", access_hash=42)
        self.data = b"\x00\x00\x00\x18ftypisom"
        self.doc = dict(id=12, access_hash=123, size=len(self.data), mime_type="video/mp4")
        self.post = dict(id=152195, peer_id={"channel_id": 45}, media={"document": self.doc})
        self.reader = MagicMock()
        self.reader.__aenter__.return_value = self.reader
        self.reader.search.resolve_username = AsyncMock(return_value={"peer": {"channel_id": 45}, "chats": [self.chat]})
        self.reader.messages.get_by_id = AsyncMock(return_value=self.post)
        self.reader.invoke_object = AsyncMock(side_effect=lambda _, args, **kw: {
            "_": "upload.file", "bytes": self.data[args["offset"]:args["offset"] + 6]})

    async def test_expired_token_renews_once_and_retries_download(self):
        class Base:
            invoke = AsyncMock(side_effect=[{"_": "eitaa_updates_expire_token"}, {"token": "new"},
                                            {"_": "upload.file"}])

        class Reader(account.RefreshTokenMixin, Base):
            pass

        client = Reader()
        client.profile = SimpleNamespace(name="test", token="old")
        client.store = AsyncMock()
        client.store.aget.return_value = SimpleNamespace(token="old")
        client.settings = MagicMock()
        client.save_profile = AsyncMock()
        self.assertEqual(await client.invoke("upload.getFile", {}, kind="download"), {"_": "upload.file"})
        self.assertEqual(client.profile.token, "new")
        client.save_profile.assert_awaited_once()
        self.assertEqual(Base.invoke.await_args_list[1].args[0], "eitaaRefreshToken")
        self.assertEqual(Base.invoke.await_args_list[2].kwargs["kind"], "download")

    def test_public_video_ranges_are_complete_or_rejected(self):
        def read(last, limit=8):
            def serve(req):
                second = "Range" in req.headers
                if second:
                    self.assertEqual(req.headers["Range"], "bytes=4-")
                return httpx.Response(206, content=b"efgh" if second else b"abcd", headers={
                    "content-type": "video/mp4", "content-range": last if second else "bytes 0-3/8"})
            with httpx.Client(transport=httpx.MockTransport(serve)) as client:
                return fetch_public(client, "https://eitaa.com/download_abc", limit, ("video/",), "Eitaa", BytesIO())
        self.assertEqual(read("bytes 4-7/8").getvalue(), b"abcdefgh")
        for span in ("bytes 0-3/8", "bytes 5-7/8", "bytes 4-7/9", "bytes 4-6/8", ""):
            with self.assertRaises(PlatformError):
                read(span)
        with self.assertRaises(PlatformError) as e:
            read("bytes 4-7/8", limit=7)
        self.assertEqual(e.exception.code, 413)

    def test_eitaayar_ignores_missing_second_video_without_using_reader(self):
        items = [dict(media_type="photo", file_id="a"), dict(media_type="video", file_id=None)]
        msg = IncomingMessage("eitaa", "news", "channel", "152194", text="تست", source_mode="eitaa_public",
                              media_type=MediaType.PHOTO, album=items)
        with (patch.object(account, "_client") as reader,
              patch("platforms.eitaa.public_preview.download_media", side_effect=lambda url, output: output.write(b"pic")),
              patch.object(EitaaClient, "_call", return_value={"message_id": 1}) as send):
            result = publish(Context(self.rule, msg))
            reader.assert_not_called()
            send.assert_called_once()
            self.assertEqual(send.call_args.args, ("sendFile", {"chat_id": "@out", "caption": "تست"}))
            self.assertFalse(result.is_split)
            self.assertEqual(len(msg.album), 2)

    @override_settings(EITAA_READER_SESSION_FILE="")
    def test_unavailable_first_video_never_promotes_next_photo(self):
        items = [dict(media_type="video", file_id=None), dict(media_type="photo", file_id="b")]
        msg = IncomingMessage("eitaa", "news", "channel", "42", text="تست", source_mode="eitaa_public",
                              media_type=MediaType.VIDEO, album=items)
        with (patch("platforms.eitaa.public_preview.download_media") as fetch,
              patch.object(EitaaClient, "_call") as send):
            with self.assertRaisesRegex(Skip, "eitaa_media_unavailable"):
                publish(Context(self.rule, msg))
            fetch.assert_not_called()
            send.assert_not_called()

    def test_eitaayar_recovers_only_first_video_and_verifies_group(self):
        items = [dict(media_type="video", file_id=None), dict(media_type="photo", file_id="b")]
        msg = IncomingMessage("eitaa", "news", "channel", "152195", text="تست", source_mode="eitaa_public",
                              media_type=MediaType.VIDEO, album=items)
        self.post["grouped_id"] = 58
        photo = dict(self.post, id=152196, media={"photo": {}})
        self.reader.messages.history = AsyncMock(return_value={"messages": [self.post, photo]})
        sent = []
        def send(method, data, files):
            sent.append((data["caption"], files["file"][1].read()))
            return {"message_id": 1}
        with (patch.object(account, "_client", return_value=self.reader),
              patch("platforms.eitaa.public_preview.download_media") as fetch,
              patch("pipeline.steps.publish.get_client", return_value=EitaaClient("dummy")),
              patch.object(EitaaClient, "_call", side_effect=send)):
            publish(Context(self.rule, msg))
            self.assertEqual(sent, [("تست", self.data)])
            fetch.assert_not_called()
            photo["grouped_id"] = 57
            with self.assertRaises(PlatformError):
                publish(Context(self.rule, msg))
            self.assertEqual(len(sent), 1)

    def test_long_album_caption_starts_on_first_file(self):
        items = [dict(media_type="photo", file_id=key) for key in ("one", "two")]
        msg = IncomingMessage("eitaa", "news", "channel", "34", text="12345 6789", source_mode="eitaa_public",
                              media_type=MediaType.PHOTO, album=items)
        api = EitaaClient("test")
        api.caption_limit = 5
        with (patch("platforms.eitaa.public_preview.download_media", side_effect=lambda url, output: output.write(b"pic")),
              patch("pipeline.steps.publish.get_client", return_value=api),
              patch.object(api, "_call", return_value={"message_id": 1}) as send):
            publish(Context(self.rule, msg))
            self.assertEqual([c.args[1].get("caption", c.args[1].get("text")) for c in send.call_args_list],
                             ["12345", "6789"])

    def test_expired_public_video_url_restarts_on_account_before_upload(self):
        msg = IncomingMessage("eitaa", "news", "channel", "152195", text="test", source_mode="eitaa_public",
                              media_type=MediaType.VIDEO, media_file_id="expired")
        def fail(url, output):
            output.write(b"partial" * 4)
            raise PlatformError("unavailable", code=410)
        def send(method, data, files):
            self.assertEqual(files["file"][1].read(), self.data)
            return {"message_id": 2}
        with (patch.object(account, "_client", return_value=self.reader),
              patch("platforms.eitaa.public_preview.download_media", side_effect=fail),
              patch("pipeline.steps.publish.get_client", return_value=EitaaClient("dummy")),
              patch.object(EitaaClient, "_call", side_effect=send) as api):
            publish(Context(self.rule, msg))
            api.assert_called_once()

    def test_video_and_sticker_go_through_sendfile(self):
        for kind in (MediaType.VIDEO, MediaType.UNSUPPORTED):
            if kind == MediaType.UNSUPPORTED:
                self.data = b"RIFF1234WEBP"
                self.doc.update(mime_type="image/webp", attributes=[{"_": "documentAttributeSticker"}])
            msg = IncomingMessage("eitaa", "news", "channel", "152195", text="Caption",
                                  media_type=kind, source_mode="eitaa_public")
            ctx = Context(self.rule, msg)
            filters.run(ctx)
            api = EitaaClient("dummy")
            uploads = []

            def send(method, data, files=None):
                if method == "sendMessage":
                    uploads.append((method, data["text"]))
                    return {"message_id": 100}
                name, stream, mime = files["file"]
                uploads.append((method, data["caption"], mime, stream.read()))
                return {"message_id": 99}

            with (patch.object(account, "_client", return_value=self.reader),
                  patch("pipeline.steps.publish.get_client", return_value=api),
                  patch.object(api, "_call", side_effect=send)):
                result = publish(ctx)
            self.assertTrue(result.has_media)
            self.assertEqual(result.message_id, "99")
            self.assertEqual(result.is_split, kind == MediaType.UNSUPPORTED)
            if kind == MediaType.UNSUPPORTED:
                self.assertEqual(uploads, [("sendFile", "", "image/webp", self.data), ("sendMessage", "Caption")])
            else:
                self.assertEqual(uploads, [("sendFile", "Caption", "video/mp4", self.data)])

    def test_caption_failure_does_not_retry_delivered_sticker(self):
        api = EitaaClient("dummy")
        with patch.object(api, "_call", side_effect=[{"message_id": 99}, PlatformError("timeout")]) as call:
            with self.assertRaises(PlatformError) as error:
                api.send_media("@out", MediaType.PHOTO, b"RIFF1234WEBP", "Caption")
        self.assertFalse(error.exception.is_transient)
        self.assertEqual([c.args[0] for c in call.call_args_list], ["sendFile", "sendMessage"])

    async def test_new_public_source_uses_existing_session_without_registration(self):
        self.source.pk = 987
        self.source.external_id = "@Other_News"
        self.chat.update(username="other_news", left=True)
        with patch.object(account, "_client", return_value=self.reader):
            output = BytesIO()
            await account.download(self.source, "152195", output)
            self.assertEqual(output.read(), self.data)
            self.reader.search.resolve_username.assert_awaited_once_with("other_news")

    def test_wildcard_excludes_nonpublic_sources_and_requires_session(self):
        for mode, handle in [("bot", "@news"), ("bale_public", "@news"), ("eitaa_public", "-123"),
                             ("eitaa_public", "@news/1"), ("eitaa_public", "@+private")]:
            self.assertFalse(account.enabled(SimpleNamespace(source_mode=mode, external_id=handle)))
        with override_settings(EITAA_READER_SESSION_FILE=""):
            self.assertFalse(account.enabled(self.source))
        with override_settings(EITAA_READER_SOURCES=set()):
            self.assertFalse(account.enabled(self.source))

    @override_settings(EITAA_READER_SOURCES={"10:@news"})
    async def test_explicit_allowlist_still_limits_access(self):
        self.assertTrue(account.enabled(self.source))
        self.source.pk = 11
        with patch.object(account, "_client") as client, self.assertRaises(PlatformError):
            await account.download(self.source, "152195", BytesIO())
        client.assert_not_called()

    async def test_public_post_access_does_not_require_membership(self):
        self.chat["left"] = True
        output = BytesIO()
        await account._download(self.reader, "news", 152195, output)
        self.assertEqual(output.read(), self.data)

    async def test_restricted_wrong_or_oversized_media_never_downloaded(self):
        for target, change in [(self.chat, {"kicked": True}), (self.chat, {"noforwards": True}),
                               (self.chat, {"restricted": True}), (self.chat, {"username": None}),
                               (self.post, {"noforwards": True}), (self.post, {"peer_id": {"channel_id": 46}}),
                               (self.doc, {"size": account.LIMIT + 1})]:
            with patch.dict(target, change), self.assertRaises(PlatformError):
                await account._download(self.reader, "news", 152195, BytesIO())
        self.reader.invoke_object.assert_not_called()

    async def test_truncated_download_fails(self):
        self.doc["size"] += 1
        with self.assertRaises(PlatformError):
            await account._download(self.reader, "news", 152195, BytesIO())

    def test_clean_text_never_opens_reader(self):
        self.rule.mode = "clean_text"
        msg = IncomingMessage("eitaa", "news", "channel", "152195", text="Caption",
                              media_type=MediaType.VIDEO, source_mode="eitaa_public")
        with patch.object(account, "_client") as reader, patch("pipeline.steps.publish.get_client") as api:
            api.return_value.text_limit = 4096
            publish(Context(self.rule, msg))
            reader.assert_not_called()
            api.return_value.send_text.assert_called_once_with("@out", "Caption")
