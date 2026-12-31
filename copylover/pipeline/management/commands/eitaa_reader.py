from tempfile import TemporaryFile

from asgiref.sync import async_to_sync
from django.core.management.base import BaseCommand, CommandError

from bots.models import Channel
from platforms.base import PlatformError
from platforms.eitaa import account


class Command(BaseCommand):
    help = "Sign in privately or check an Eitaa file without publishing it."

    def add_arguments(self, parser):
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--login", action="store_true")
        group.add_argument("--check", type=int, nargs=2, metavar=("SOURCE_ID", "POST_ID"))

    def handle(self, *args, **options):
        try:
            if options["login"]:
                async_to_sync(account.login)()
                self.stdout.write("Eitaa reader session saved.")
                return
            source_id, post_id = options["check"]
            source = Channel.objects.get(pk=source_id, source_mode="eitaa_public")
            with TemporaryFile() as stream:
                kind, name = async_to_sync(account.download)(source, post_id, stream)
                self.stdout.write(f"{kind} {name} {stream.seek(0, 2)} bytes. Nothing published.")
        except PlatformError as exc:
            raise CommandError(str(exc)) from None
        except Exception as exc:
            raise CommandError(f"Eitaa reader: {type(exc).__name__}") from None
