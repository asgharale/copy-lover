from django.core.cache import cache
from django.db.models import Q
from django.utils.dateparse import parse_datetime

from bots.models import Channel


def find_channel(bot, msg) -> Channel | None:
    key = f"chan:{bot.pk}:{msg.chat_id}"
    pk = cache.get(key)
    if pk:
        ch = Channel.objects.filter(pk=pk, bot=bot, source_mode=Channel.SourceMode.BOT).first()
        if ch:
            return ch
    q = Q(external_id=msg.chat_id)
    if msg.chat_username:
        uname = msg.chat_username.lstrip("@")
        q |= Q(external_id__iexact=f"@{uname}") | Q(username__iexact=uname)
    ch = Channel.objects.filter(bot=bot, source_mode=Channel.SourceMode.BOT).filter(q).first()
    if ch:
        cache.set(key, ch.pk, 300)
    return ch


def current_source(rule, msg) -> bool:
    source = rule.source
    if msg.source_mode != source.source_mode:
        return False
    if source.source_mode not in Channel.AUTOMATIC_SOURCES:
        return True
    if not source.watch_started_at or msg.watch_started_at != source.watch_started_at.isoformat():
        return False
    published = parse_datetime(msg.published_at) if msg.published_at else None
    return bool(published and published.tzinfo and published > max(source.watch_started_at, rule.created_at))


def watched_channels(mode, platform):
    return list(Channel.objects.filter(
        source_mode=mode, bot__platform=platform, watch_started_at__isnull=False,
        bot__is_active=True, outgoing_rules__is_active=True,
        outgoing_rules__destination__source_mode=Channel.SourceMode.BOT,
        outgoing_rules__destination__bot__is_active=True,
    ).distinct())
