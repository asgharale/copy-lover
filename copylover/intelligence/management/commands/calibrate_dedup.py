from django.core.management.base import BaseCommand

from intelligence.models import PendingShare
from routing.models import CopyRule


class Command(BaseCommand):
    help = "Suggest a duplicate threshold per owner from approve/reject decisions."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--min-samples", type=int, default=20)

    def handle(self, *args, **o):
        S = PendingShare.Status
        decided = PendingShare.objects.filter(status__in=[S.APPROVED, S.REJECTED])
        for owner_id in decided.values_list("rule__owner_id", flat=True).distinct():
            # rejected = admin agreed it IS a duplicate
            data = [(sim, st == S.REJECTED) for sim, st in
                    decided.filter(rule__owner_id=owner_id).values_list("similarity", "status")]
            if len(data) < o["min_samples"] or len({d for _, d in data}) < 2:
                self.stdout.write(f"owner {owner_id}: not enough decisions ({len(data)})")
                continue
            best_t, best_acc = max(
                ((t, sum((s >= t) == dup for s, dup in data) / len(data))
                 for t in sorted({round(s, 3) for s, _ in data})),
                key=lambda x: (x[1], x[0]))
            self.stdout.write(f"owner {owner_id}: threshold {best_t} (accuracy {best_acc:.2f}, n={len(data)})")
            if o["apply"]:
                CopyRule.objects.filter(owner_id=owner_id).update(dedup_threshold=best_t)
