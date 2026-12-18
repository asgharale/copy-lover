from bots.models import Channel, Platform
from pipeline.public_watch import PublicWatchCommand, poll_preview
from platforms.eitaa.public_preview import read_preview


def poll_channel(client, channel):
    poll_preview(client, channel, Channel.SourceMode.EITAA_PUBLIC, read_preview)


class Command(PublicWatchCommand):
    help = "Check public Eitaa previews for opted-in channels without signing in to Eitaa."
    source_mode = Channel.SourceMode.EITAA_PUBLIC
    platform = Platform.EITAA
    poll_channel = staticmethod(poll_channel)
