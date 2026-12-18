from django.core.cache import cache
from django.db.models import Q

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
