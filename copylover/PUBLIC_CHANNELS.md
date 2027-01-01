# Copying from public channels

Run `python manage.py migrate` before setting up these sources. Set the source channel's **روش دریافت پیام** setting in Django admin or the channel menu. Use its public `@username` and create a copy rule pointing to a channel where your destination bot can publish. Use sources that allow you to republish their posts.

For the Telegram account reader and the Bale and Eitaa public previews, turn on **پایش پیام‌های جدید** in the source channel's form. You can also use **شروع پایش عمومی از همین حالا** in the Channels list or **پایش عمومی** in the control bot. Only posts published after you enable watching and create an active copy rule are eligible. Stopping and restarting sets a new cutoff.

## Connect a copy channel to user channels

In **کانال‌ها**, select **اتصال به مقصد** beside the source. Pick a destination owned by the same account. Save one rule per destination. Leave the rule inactive to try **پیش‌نمایش پیام** before publishing. The preview checks text and caption formatting without sending a post. It does not process image pixels.

- **فقط متن** skips posts containing media. **متن و کپشن، بدون لینک و رسانه** also accepts captions and removes attachments and links.
- **تغییر کلمات و شکلک‌ها** accepts one literal edit per line. Use `🔴 => 🟢` to replace an icon or a word by itself to remove it. Rule entries override the same source phrases. Replacements run once before adding the prefix and suffix.
- **متن ابتدای پیام** and **متن انتهای پیام** surround the body with blank lines. An empty suffix uses the destination signature. The link-free mode also cleans the prefix and suffix.
- Upload up to four reference logos on the source. Choose **حذف** to reconstruct the background or **جایگزینی** to use the same numbered destination logo. An empty destination slot removes the matching source logo. Unmatched photos pass through in both modes.

## Telegram account reader

1. Join the public channel with the Telegram user account you want the reader to use. The copy bot can stay out of the source channel.
2. Set `TELEGRAM_READER_API_ID` and `TELEGRAM_READER_API_HASH` in `.env` using [Telegram’s API development tools](https://core.telegram.org/api/obtaining_api_id). Install the dependencies in `requirements.txt`.
3. Run `python manage.py watch_telegram_channels --login` from the project directory and sign in locally. It saves the reader session to the Git-ignored `.telegram-reader.session`. Keep that file private. To store it elsewhere, set `TELEGRAM_READER_SESSION_FILE` to a path outside the repository. The reader also uses `TELEGRAM_PROXY` when configured.
4. Choose **خواندن با حساب تلگرام** for the source channel. Run `python manage.py watch_telegram_channels` with the app’s existing Celery workers, or use `--once` to check the sources once. The publishing worker needs access to the reader session to download Telegram media.

The reader checks for posts published after the watch request, including posts published before the watcher’s first check. It handles text, supported media, and albums, and skips content with Telegram forwarding restrictions.

## Bale public preview

Choose **پیش‌نمایش عمومی بله**, start watching the channel, and run `python manage.py watch_bale_channels` with the existing Celery workers. Add `--once` to check enabled sources once. The watcher reads `https://ble.ir/s/<username>` and uses the public web preview’s post IDs and timestamps. The destination bot still needs permission to publish.

The preview works without a Bale account. It includes a limited window of recent posts, so a busy channel can publish more posts between checks than the preview shows. The watcher checks that window without paging through older posts. If Bale changes the preview format, the watcher reports the parsing error.

## Bale forwarded messages

Select **ارسال پیام بازنشرشده به ربات بله** for the source and make sure the copy bot is receiving updates through its webhook or polling. From your verified Bale account, use Bale’s **Forward** action to send a public channel post directly to that bot. The existing `/link` pairing also works. Bale must include the original public channel username and message ID in the forward.

Each forward starts a copy attempt for that specific post. [Bale Bot API](https://docs.bale.ai/)

## Eitaa public preview

Choose **پیش‌نمایش عمومی ایتا**, enter the channel’s public username, create a copy rule, and start watching. Run `python manage.py watch_eitaa_channels` with the existing Celery workers, or add `--once` to check enabled sources once.

The watcher reads the recent window at `https://eitaa.com/<username>`. It copies text and attachments served by the preview. In media mode it skips unavailable single files without generating a post link. A busy channel can publish more posts between checks than the preview shows.

Public sources use the original post ID to avoid duplicate copies. In the source channel's form, use **الگوهای امضا (دستی)** for footers to remove and **کلمات تبلیغاتی** for phrases that should skip the whole post.

For recurring logo attachments, select **همه** in the rule and open **کانال مبدأ · حذف فایل تکراری و ارسال فقط متن** on the source. Upload up to two complete stills and two animated GIFs (8 MiB each, GIFs up to 20 seconds and 240 frames). Each attachment is compared separately. Matching files are omitted, keeping the caption and other files in order. Short MP4 conversions are compared by sampled frames. Larger files pass through this filter. Remove a reference to disable it.

For **رد کامل پیام استیکر تبلیغاتی**, upload up to three optional static sticker samples per source. A matching sticker suppresses the entire message, including its caption. Ordinary photos bypass those three samples. Replace an upload or check its clear box and save to remove it.

For Eitaayar destinations, only the first album item is downloaded and sent with the post caption. Remaining items are ignored even if the first file is filtered or unavailable. Only overflow text is sent separately. Other destinations supporting media groups receive consecutive photos and videos in groups of up to ten. Public downloads follow validated byte ranges. For unavailable videos in an album, the account reader checks the group ID and member order before downloading.

Enable **حذف تبلیغات** and **استفاده از هوش مصنوعی** in the copy rule to classify text with a language model. Configure `GEMINI_API_KEY` and `GEMINI_MODEL`, `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`, or `CUSTOM_BASE_URL`, `CUSTOM_API_KEY`, and `CUSTOM_MODEL` in the server's environment. The rule form shows whether a provider is configured. The worker applies the local checks if the provider is unavailable or its daily budget is exhausted.

In **جایگزینی**, slots 1–4 are independent. For example, source 3 uses destination 3 even if slots 1 and 2 are empty. Removing destination 3 leaves only background reconstruction for that match. Use tight crops for references. The result depends on the background. In **طبق تنظیمات کانال مقصد**, enabling **درج لوگو روی تصاویر** applies the same mapping and adds destination logo 1 to unmatched photos if present. **بدون تغییر** disables logo processing.

## Rubika public channels to Eitaa

The existing public watcher polls Rubika using a dedicated normal account through the unofficial RubPy client. The selected Eitaa bot publishes to the destination. Only public channels with readable posts and no detected sharing restriction are supported. The reader checks a recent window of up to 50 posts per poll. It reuses the channel ID while checking its username and permissions each time. A Rubika rate limit pauses Rubika requests for five minutes. It never joins channels automatically.

Install `requirements-rubika.txt` in the Copylover virtual environment. Set `RUBIKA_READER_SESSION_FILE=/opt/copylover/state/rubika/reader.rp` outside the repository in a private directory accessible to the service user. Run the commands as that user in the Django directory. Enter the phone, code and optional password privately in the terminal. The session grants access to your account. Never share it.

1. Run `python manage.py rubika_reader --login` once.
2. Select **خواندن کانال عمومی روبیکا با حساب کاربری** for a source, keep its Eitaa publishing bot and configure the copy rule. Leave watching off until ready.
3. Run `python manage.py rubika_reader --check 12` using the source ID from the edit URL. This verifies the channel without sending posts. Confirm the displayed destination.
4. Run `python manage.py rubika_reader --enable 12` to watch new posts only. Repeating the command keeps the original start time. Stop via the channel page. The regular `watch_public_channels` process handles polling.

## Optional Eitaa account reader

The public watcher still discovers new posts. When the preview identifies a single app-only video or unsupported attachment, the publishing worker can look up that exact post with a dedicated account. The worker downloads up to 50 MiB into a temporary file. The destination bot uploads MP4, WebP, PNG, WebM or TGS files via Eitaayar. Sticker files may appear as images or documents. There is no native forward or account-based posting. Media missing from the preview entirely, individual missing album items and protected content are outside this reader's scope.

1. Use a dedicated account you control. Membership is optional when Eitaa allows public access. Review the [unofficial client](https://github.com/MokhtariF1/eitaa-cli/tree/685a71e12d78cf58cb18074e08aad4c8e06981a0) before signing in. The session can access the account and must stay private.
2. In the worker's virtual environment install `python -m pip install -r requirements-eitaa.txt`. Set the following once for the worker and management commands. The wildcard covers all current and future public Eitaa sources across customers. It never joins channels. To limit access instead, use comma-separated source IDs and usernames such as `10:@media_news_official,11:@pedarefetneh`.

   ```dotenv
   EITAA_READER_SESSION_FILE=/opt/copylover/state/eitaa/reader.json
   EITAA_READER_SOURCES=*
   ```

3. Run `python manage.py eitaa_reader --login` interactively as the worker's service user. Enter the phone number and code only in your own terminal. Keep the session outside the repository in a private directory with file mode 600. Never send the file or code to anyone.
4. Run `python manage.py eitaa_reader --check 10 152195` and `python manage.py eitaa_reader --check 10 152199` to test downloads without publishing, writing logs to the database or moving the watcher cursor. Use a recent accessible post if an example has expired.
5. After a successful check, restart the publishing worker. Use **همه** for the selected copy rule. Text-only rules keep their existing behavior. To disable the reader, clear `EITAA_READER_SOURCES` and restart the worker. Revoke the session in Eitaa when no longer needed.
