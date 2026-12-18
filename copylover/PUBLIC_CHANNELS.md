# Copying from public channels

Run `python manage.py migrate` before setting up these sources. Set the source channel's **روش دریافت پیام** setting in Django admin or the channel menu. Use its public `@username` and create a copy rule pointing to a channel where your destination bot can publish. Use sources that allow you to republish their posts.

## Telegram account reader

1. Join the public channel with the Telegram user account you want the reader to use. The copy bot can stay out of the source channel.
2. Set `TELEGRAM_READER_API_ID` and `TELEGRAM_READER_API_HASH` in `.env` using [Telegram’s API development tools](https://core.telegram.org/api/obtaining_api_id). Install the dependencies in `requirements.txt`.
3. Run `python manage.py watch_telegram_channels --login` from the project directory and sign in locally. It saves the reader session to the Git-ignored `.telegram-reader.session`. Keep that file private. To store it elsewhere, set `TELEGRAM_READER_SESSION_FILE` to a path outside the repository. The reader also uses `TELEGRAM_PROXY` when configured.
4. Choose **خواندن با حساب تلگرام** for the source channel. Run `python manage.py watch_telegram_channels` with the app’s existing Celery workers, or use `--once` to check the sources once. The publishing worker needs access to the reader session to download Telegram media.

The first check records the latest post without copying older history. Later checks copy new posts only. The reader handles text, supported media, and albums, and skips content with Telegram forwarding restrictions. This mode does not sync edits to previously copied posts.

## Bale forwarded messages

Select **ارسال پیام بازنشرشده به ربات بله** for the source and make sure the copy bot is receiving updates through its webhook or polling. From your verified Bale account, use Bale’s **Forward** action to send a public channel post directly to that bot. The existing `/link` pairing also works. Bale must include the original public channel username and message ID in the forward.

This mode uses Bale’s documented forwarding metadata and does not receive later posts automatically. Automatic reading with the official Bale Bot API still requires the source channel to deliver updates to the bot. [Bale Bot API](https://docs.bale.ai/)

Both modes apply configured signature patterns and ad keywords locally. They use the original post ID to avoid duplicate copies and do not send posts to AI providers or use embedding-based deduplication.
