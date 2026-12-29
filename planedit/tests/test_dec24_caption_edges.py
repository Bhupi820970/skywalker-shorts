"""Caption words follow the speech: a subtitle word the audio gives no support to (bracketed by matched words) is
dropped, and confident spoken words missing at the very start or end of a clip are added. Generic words only."""
import os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import srt_caps as SC  # noqa: E402


class HW(str):
    raw = ""
    prob = None


def heard(items, t0=0.0, step=0.3, prob=0.95):
    out = []
    for i, it in enumerate(items):
        w, p = it if isinstance(it, tuple) else (it, prob)
        x = HW(w.lower().strip(".,?!")); x.raw = w; x.prob = p
        out.append((t0 + i * step, t0 + i * step + 0.25, x))
    return out


def caps_of(words, t0=0.0, step=0.3):
    return [(t0 + i * step, t0 + i * step + 0.25, w) for i, w in enumerate(words)]


def words(caps):
    return [str(w) for _, _, w in caps]


class Edges(unittest.TestCase):
    def test_unsupported_unheard_subtitle_word_is_dropped(self):
        caps = caps_of("You've surely put quite the thing here".split())
        ws = heard("youve put quite the thing here".split())
        out, n = SC.prefer_heard_words(caps, ws, support=lambda a, b, w: 0.0 if str(w) == "surely" else 0.9)
        self.assertNotIn("surely", words(out))
        self.assertEqual(n, 1)

    def test_supported_unheard_subtitle_word_stays(self):
        caps = caps_of("You've surely put quite the thing here".split())
        ws = heard("youve put quite the thing here".split())
        out, n = SC.prefer_heard_words(caps, ws, support=lambda a, b, w: 0.7)
        self.assertIn("surely", words(out))
        out2, _ = SC.prefer_heard_words(caps, ws)
        self.assertIn("surely", words(out2))

    def test_confident_spoken_words_missing_at_start_are_added(self):
        caps = caps_of("so often in this place".split(), t0=0.9)
        ws = heard("Many folks die so often in this place".split(), t0=0.0)
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual([w.lower() for w in words(out)][:3], ["many", "folks", "die"])
        self.assertEqual(n, 1)

    def test_low_confidence_start_words_are_not_added(self):
        caps = caps_of("so often in this place".split(), t0=0.9)
        ws = heard([("Many", 0.3), ("folks", 0.9), "die", "so", "often", "in", "this", "place"], t0=0.0)
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual(words(out), "so often in this place".split())


    def test_start_word_added_when_first_caption_pulled_early(self):
        # Alignment on captions missing the opening word can pull caps[0][0] into that word's tail
        caps = [(0.58, 1.04, "leave"), (1.04, 1.34, "so"), (1.34, 1.78, "often")]
        ws = [
            (0.18, 0.74, self._hw("Hikers", 0.81)),
            (0.74, 1.04, self._hw("leave", 0.99)),
            (1.04, 1.34, self._hw("so", 0.99)),
            (1.34, 1.78, self._hw("often", 0.99)),
        ]
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual([w.lower() for w in words(out)], ["hikers", "leave", "so", "often"])
        self.assertEqual(n, 1)
        self.assertAlmostEqual(out[0][0], 0.18, places=2)
        self.assertGreaterEqual(out[1][0], out[0][1] - 0.01)

    def test_end_word_added_when_last_caption_stretched_late(self):
        caps = [(0.10, 0.40, "keep"), (0.40, 0.95, "moving")]
        ws = [
            (0.10, 0.40, self._hw("keep", 0.98)),
            (0.40, 0.72, self._hw("moving", 0.98)),
            (0.75, 1.15, self._hw("forward", 0.91)),
        ]
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual([w.lower() for w in words(out)], ["keep", "moving", "forward"])
        self.assertEqual(n, 1)
        self.assertLessEqual(out[1][1], out[2][0] + 0.01)

    @staticmethod
    def _hw(raw, prob):
        x = HW(raw.lower().strip(".,?!")); x.raw = raw; x.prob = prob
        return x

if __name__ == "__main__":
    unittest.main()
