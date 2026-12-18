from django.db import models


class AlbumItem(models.Model):
    """Buffer: photos of one album arrive as separate updates; we wait a few seconds and join them."""
    channel = models.ForeignKey("bots.Channel", on_delete=models.CASCADE)
    group_id = models.CharField(max_length=80)
    message_id = models.CharField(max_length=50)
    data = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("channel", "group_id", "message_id")]


class TelegramReadCursor(models.Model):
    channel = models.OneToOneField("bots.Channel", on_delete=models.CASCADE)
    peer_id = models.BigIntegerField()
    last_message_id = models.BigIntegerField(default=0)
    watch_started_at = models.DateTimeField(null=True)


class PublicReadCursor(models.Model):
    channel = models.OneToOneField("bots.Channel", on_delete=models.CASCADE)
    peer_id = models.CharField(max_length=100)
    watch_started_at = models.DateTimeField()
    last_post_at = models.DateTimeField()
    last_post_ids = models.JSONField(default=list)
