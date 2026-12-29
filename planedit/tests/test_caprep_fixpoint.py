"""Caption repeat removal must never leave a repeat that the final check counts (synthetic data only)."""
import os, sys, random, base64, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
import build2 as B  # noqa: E402
B.log = lambda *a, **k: None


def words_from(toks, gaps):
    out, t = [], 0.0
    for tok, g in zip(toks, gaps):
        t += g; out.append({"t0": t, "t1": t + 0.3, "word": tok}); t += 0.3
    return out


class CaptionRepeatFixpoint(unittest.TestCase):
    def test_new_repeat_after_removal_is_also_removed(self):
        toks = "a b b a b b b b b b b a".split()
        gaps = [0.1] * 8 + [3.5, 0.1, 0.1, 3.5]
        self.assertEqual(B.count_repeated_phrases(B.drop_repeated_phrases(words_from(toks, gaps))), 0)

    def test_random_never_leaves_counted_repeat(self):
        rnd = random.Random(7)
        for _ in range(3000):
            n = rnd.randint(6, 16)
            toks = [rnd.choice("abc") for _ in range(n)]
            gaps = [rnd.choice([0.1, 0.1, 0.1, 3.5]) for _ in range(n)]
            self.assertEqual(B.count_repeated_phrases(B.drop_repeated_phrases(words_from(toks, gaps))), 0)


if __name__ == "__main__":
    unittest.main()
