from bots.models import Channel, Platform
from pipeline.public_watch import PublicWatchCommand, poll_preview
from platforms.bale.public_preview import read_preview


def poll_channel(client, channel):
    poll_preview(client, channel, Channel.SourceMode.BALE_PUBLIC, read_preview)


class Command(PublicWatchCommand):
    help = "Check public Bale previews for opted-in channels without signing in to Bale."
    source_mode = Channel.SourceMode.BALE_PUBLIC
    platform = Platform.BALE
    poll_channel = staticmethod(poll_channel)
