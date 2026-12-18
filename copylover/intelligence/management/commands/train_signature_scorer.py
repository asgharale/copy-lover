from django.core.cache import cache
from django.core.management.base import BaseCommand

from intelligence import signatures as sig
from intelligence.models import LineStat, MLWeights


class Command(BaseCommand):
    help = "Fit the signature scorer on lines you labeled in the admin (needs scikit-learn)."

    def handle(self, *args, **opts):
        from sklearn.linear_model import LogisticRegression
        from sklearn.model_selection import cross_val_score

        labeled = (LineStat.objects.filter(decided_by=LineStat.DecidedBy.ADMIN)
                   .exclude(verdict=LineStat.Verdict.UNKNOWN).select_related("channel"))
        hints, X, y = {}, [], []
        for s in labeled:
            if s.channel_id not in hints:
                hints[s.channel_id] = (*sig.channel_hints(s.channel), sig.messages_seen(s.channel))
            kws, names, seen = hints[s.channel_id]
            f = sig.line_features(s.sample, s, seen, kws, names)
            X.append([f[k] for k in sig.FEATURES])
            y.append(1 if s.verdict == LineStat.Verdict.SIGNATURE else 0)
        if len(y) < 30 or len(set(y)) < 2:
            self.stdout.write(f"Need >= 30 labels with both classes (have {len(y)}). Label more lines in the admin.")
            return
        model = LogisticRegression(class_weight="balanced", max_iter=1000).fit(X, y)
        self.stdout.write(f"train accuracy: {model.score(X, y):.2f}")
        if len(y) >= 50:
            self.stdout.write(f"5-fold CV accuracy: {cross_val_score(model, X, y, cv=5).mean():.2f}")
        weights = {"bias": float(model.intercept_[0]),
                   **{k: float(w) for k, w in zip(sig.FEATURES, model.coef_[0])}}
        MLWeights.objects.update_or_create(name="signature", defaults={"weights": weights, "samples": len(y)})
        cache.delete("sig:weights")
        self.stdout.write(f"saved weights: {weights}")
