import json
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from bots.models import Bot
from pipeline.tasks import process_update


@csrf_exempt
@require_POST
def receive(request, platform, secret):
    bot_id = (Bot.objects.filter(webhook_secret=secret, platform=platform, is_active=True)
              .values_list("id", flat=True).first())
    if bot_id is None:
        return HttpResponse(status=404)
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)
    process_update.delay(bot_id, payload)     # answer fast, work happens in Celery
    return JsonResponse({"ok": True})