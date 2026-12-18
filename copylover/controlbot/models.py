from django.db import models

from core.models import TimeStampedModel


class ConversationState(TimeStampedModel):
    platform = models.CharField(max_length=20)
    chat_id = models.CharField(max_length=32)
    menu_message_id = models.CharField(max_length=32, blank=True)
    flow = models.JSONField(default=dict, blank=True)       # the wizard the admin is in the middle of

    class Meta:
        unique_together = [("platform", "chat_id")]


class PollOffset(models.Model):
    platform = models.CharField(max_length=20, unique=True)
    last_update_id = models.BigIntegerField(default=0)
