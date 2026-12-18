import json
import secrets as pysecrets

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .clients import configured_platforms
from .tasks import handle_update


@csrf_exempt
@require_POST
def webhook(request, platform, secret):
    expected = settings.CONTROL_WEBHOOK_SECRET
    if (not expected or not pysecrets.compare_digest(secret.encode(), expected.encode())
            or platform not in configured_platforms()):
        return HttpResponse(status=404)
    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)
    if not isinstance(payload, dict):
        return HttpResponse(status=400)
    handle_update.delay(platform, payload)
    return JsonResponse({"ok": True})
