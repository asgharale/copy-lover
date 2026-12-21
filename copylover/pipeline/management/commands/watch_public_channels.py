from bots.models import Channel, Platform
from pipeline.public_watch import PublicWatchCommand
from .watch_bale_channels import poll_channel as poll_bale
from .watch_eitaa_channels import poll_channel as poll_eitaa


class Command(PublicWatchCommand):
    help = "Watch Bale and Eitaa public channels in one process."

    def get_sources(self):
        return [
            (Channel.SourceMode.BALE_PUBLIC, Platform.BALE, poll_bale),
            (Channel.SourceMode.EITAA_PUBLIC, Platform.EITAA, poll_eitaa),
        ]
