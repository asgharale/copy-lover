from bots.models import Channel, Platform
from pipeline.public_watch import PublicWatchCommand, poll_preview
from platforms.rubika.account import read_preview
from .watch_bale_channels import poll_channel as poll_bale
from .watch_eitaa_channels import poll_channel as poll_eitaa


def poll_rubika(client, channel):
    poll_preview(client, channel, Channel.SourceMode.RUBIKA_ACCOUNT, read_preview)


class Command(PublicWatchCommand):
    help = "Watch Bale, Eitaa and Rubika public channels in one process."

    def get_sources(self):
        return [
            (Channel.SourceMode.BALE_PUBLIC, Platform.BALE, poll_bale),
            (Channel.SourceMode.EITAA_PUBLIC, Platform.EITAA, poll_eitaa),
            (Channel.SourceMode.RUBIKA_ACCOUNT, Platform.EITAA, poll_rubika),
        ]
