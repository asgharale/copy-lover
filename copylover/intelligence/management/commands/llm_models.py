import httpx
from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "List the model ids each configured provider offers (so you set *_MODEL correctly)."

    def add_arguments(self, parser):
        parser.add_argument("--grep", default="")
        parser.add_argument("--free", action="store_true", help="only models priced at 0 (OpenRouter)")

    def handle(self, *args, **o):
        if not settings.LLM_PROVIDERS:
            self.stdout.write("No provider configured: set GEMINI_API_KEY / OPENROUTER_API_KEY.")
        for p in settings.LLM_PROVIDERS:
            self.stdout.write(f"\n== {p['name']} (current model: {p['model'] or 'NOT SET'})")
            try:
                r = httpx.get(f"{p['base_url']}/models", headers={"Authorization": f"Bearer {p['api_key']}"},
                              timeout=20)
                r.raise_for_status()
                body = r.json()
            except Exception as e:
                self.stdout.write(f"  failed: {type(e).__name__} {e}")
                continue
            for m in body.get("data") or body.get("models") or []:
                mid = m.get("id") or m.get("name") or ""
                price = (m.get("pricing") or {}).get("prompt")
                is_free = price is not None and str(price) in ("0", "0.0")
                if o["free"] and not is_free:
                    continue
                if o["grep"].lower() not in mid.lower():
                    continue
                self.stdout.write(f"  {mid}{'  [free]' if is_free else ''}")
