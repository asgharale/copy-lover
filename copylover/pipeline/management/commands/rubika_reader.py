from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from bots.models import Channel
from pipeline.models import PublicReadCursor
from platforms.base import PlatformError
from platforms.rubika import account


class Command(BaseCommand):
    help = "Sign in to Rubika, check a public channel without sending, or enable new posts."

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--login", action="store_true")
        mode.add_argument("--check", type=int, metavar="SOURCE_ID")
        mode.add_argument("--enable", type=int, metavar="SOURCE_ID")

    def handle(self, *args, **options):
        try:
            if options["login"]:
                account.run(account.login(), 300)
                self.stdout.write("Rubika session saved. No channels activated.")
                return
            channel = Channel.objects.get(pk=options["check"] or options["enable"],
                                          source_mode=Channel.SourceMode.RUBIKA_ACCOUNT,
                                          bot__platform="eitaa", bot__is_active=True)
            peer, posts = account.read_preview(None, channel.external_id)
            if not posts:
                raise CommandError("No readable public posts. Nothing activated.")
            targets = list(channel.outgoing_rules.filter(is_active=True, destination__bot__is_active=True)
                           .values_list("destination__external_id", flat=True))
            self.stdout.write(f"{channel.external_id} -> {', '.join(targets)}. Readable posts: {len(posts)}. Nothing sent.")
            if options["enable"]:
                if not targets:
                    raise CommandError("No active destination.")
                with transaction.atomic():
                    current = Channel.objects.select_for_update().get(
                        pk=channel.pk, source_mode=channel.source_mode, external_id=channel.external_id,
                        bot_id=channel.bot_id)
                    if current.watch_started_at:
                        self.stdout.write("Already active. Original start time kept.")
                        return
                    started = timezone.now()
                    PublicReadCursor.objects.update_or_create(channel=current, defaults={
                        "peer_id": peer, "watch_started_at": started,
                        "last_post_at": started, "last_post_ids": [],
                    })
                    current.watch_started_at = started
                    current.watch_warning = ""
                    current.save(update_fields=["watch_started_at", "watch_warning"])
                self.stdout.write(f"Watching new posts after {started.isoformat()}")
        except Channel.DoesNotExist:
            raise CommandError("Check the Rubika source ID and its active Eitaa bot.") from None
        except PlatformError as exc:
            raise CommandError(str(exc)) from None
