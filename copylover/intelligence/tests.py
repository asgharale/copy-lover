import math
from types import SimpleNamespace

from django.test import SimpleTestCase

from core.text import extract_numbers, skeleton
from intelligence import signatures as sig
from intelligence.dedup import adjust_for_numbers
from intelligence.embeddings import HashEmbedder


def cos(a, b):
    return sum(x * y for x, y in zip(a, b))


class TextTests(SimpleTestCase):
    def test_skeleton(self):
        self.assertEqual(skeleton("🔴 ورزش‌سه را دنبال کنید!"), "ورزش سه را دنبال کنید")

    def test_numbers_persian_digits(self):
        self.assertEqual(extract_numbers("نتیجه ۲-۱"), ["1", "2"])

    def test_number_penalty(self):
        self.assertLess(adjust_for_numbers(0.95, ["1", "2"], ["0", "3"]), 0.80)
        self.assertEqual(adjust_for_numbers(0.95, ["1", "2"], ["1", "2"]), 0.95)


class SignatureTests(SimpleTestCase):
    def feats(self, line, **stat):
        s = SimpleNamespace(count=stat.get("count", 0), tail_count=stat.get("tail", 0)) if stat else None
        return sig.line_features(line, s, stat.get("seen", 0), [], {skeleton("ورزش انقلابی")})

    def test_name_cta_ref_is_removed(self):
        f = self.feats("ورزش انقلابی را دنبال کنید @varzesh_ch")
        self.assertGreaterEqual(sig.score(f, sig.DEFAULT_WEIGHTS), sig.REMOVE_THRESHOLD)

    def test_plain_news_is_kept(self):
        f = self.feats("ورزش انقلابی: تیم ملی امروز بازی دارد")
        self.assertLess(sig.score(f, sig.DEFAULT_WEIGHTS), sig.AMBIGUOUS_LOW)

    def test_frequent_line_is_removed(self):
        f = self.feats("🔥 ما را دنبال کنید", count=40, tail=38, seen=50)
        self.assertGreaterEqual(sig.score(f, sig.DEFAULT_WEIGHTS), sig.REMOVE_THRESHOLD)


class EmbedderTests(SimpleTestCase):
    def test_similar_texts_closer_than_unrelated(self):
        e = HashEmbedder(384)
        a, b, c = e.embed(["تیم ملی فوتبال امروز بازی مهمی دارد",
                           "امروز تیم ملی فوتبال بازی مهمی دارد",
                           "قیمت دلار در بازار امروز افزایش یافت"])
        self.assertAlmostEqual(cos(a, a), 1.0, places=5)
        self.assertGreater(cos(a, b), cos(a, c))


class AIHelperTests(SimpleTestCase):
    def test_parse_json_ignores_noise(self):
        from intelligence.llm import _parse_json
        self.assertEqual(_parse_json('<think>hm</think>```json\n{"ad": true}\n```'), {"ad": True})
        self.assertIsNone(_parse_json("no json here"))

    def test_fit_truncates_and_normalizes(self):
        from intelligence.embeddings import _fit
        v = _fit([3.0, 4.0, 12.0], 2)
        self.assertAlmostEqual(sum(x * x for x in v), 1.0)
        with self.assertRaises(RuntimeError):
            _fit([1.0], 2)
