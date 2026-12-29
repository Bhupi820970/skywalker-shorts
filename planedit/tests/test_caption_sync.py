"""Caption timing checks for the dialogue clips: the second transcription pass may only fix clearly misplaced
caption words, its own constant timing bias must never be copied onto the captions, and the sync check must
measure something real (it used to compare the captions with the very pass they were copied from).
Run: python3 tests/test_caption_sync.py   (no network, no models: the transcription pass is simulated)."""
import os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "a" * 44)
import build2 as B  # noqa: E402

B.log = lambda *a, **k: None
B.note = lambda *a, **k: None
B.vocals = lambda *a, **k: None          # no audio here: snap_onsets leaves times unchanged

ST, D = 10.0, 20.0
WORDS = ["we", "need", "to", "leave", "before", "the", "rain", "starts",
         "but", "i", "left", "the", "keys",
         "where", "did", "you", "put", "them", "last"]
TRUTH = [0.50, 0.80, 1.10, 1.25, 1.45, 1.90, 2.05, 2.25,
         5.00, 5.30, 5.45, 5.65, 5.85,
         9.00, 9.30, 9.45, 9.70, 10.10, 10.25]


def caps_at(times, words=WORDS):
    return [(t, t + 0.25, w) for t, w in zip(times, words)]


def set_reference(times, words=WORDS):
    """simulate the independent second transcription pass (clip-relative times)."""
    def fake(src, start, dur, model="small.en", vad=True):
        pre = ST - start
        return [(t + pre, t + pre + 0.25, B.W(w)) for t, w in zip(times, words)]
    B.src_words = fake


def starts(caps):
    return [round(a, 3) for a, _, _ in caps]


class CaptionSync(unittest.TestCase):
    def test_reference_bias_is_not_copied(self):
        # captions already on the spoken words; the second pass hears every word 0.27 s early (model bias)
        set_reference([t - 0.27 for t in TRUTH])
        out = B.resync("x", ST, D, caps_at(TRUTH))
        for a, t in zip(starts(out), TRUTH):
            self.assertAlmostEqual(a, t, delta=0.03)

    def test_gross_outlier_line_start_is_fixed(self):
        # one line start sits 1.2 s early (the reported "caption before the scene"); the rest is right
        bad = list(TRUTH); bad[8] -= 1.2
        set_reference([t - 0.27 for t in TRUTH])
        out = B.resync("x", ST, D, caps_at(bad))
        self.assertAlmostEqual(starts(out)[8], TRUTH[8], delta=0.1)
        for i in (0, 4, 13, 18):
            self.assertAlmostEqual(starts(out)[i], TRUTH[i], delta=0.03)

    def test_lone_short_word_match_does_not_move_caption(self):
        # the second pass misses most words and hears "you" only in another place: no move from one short word
        set_reference([3.0], ["you"])
        out = B.resync("x", ST, D, caps_at(TRUTH))
        for a, t in zip(starts(out), TRUTH):
            self.assertAlmostEqual(a, t, delta=0.03)

    def test_stretched_heard_word_is_not_an_anchor(self):
        # the second pass pulls the first word after a long pause 4.5 s back into the silence: never follow it
        ref = [t - 0.27 for t in TRUTH]
        ends = [r + 0.25 for r in ref]
        ref[13] -= 4.5; ref[14] -= 4.4
        def fake(src, start, dur, model="small.en", vad=True):
            pre = ST - start
            return [(a + pre, e + pre, B.W(w)) for a, e, w in zip(ref, ends, WORDS)]
        B.src_words = fake
        out = B.resync("x", ST, D, caps_at(TRUTH))
        for a, t in zip(starts(out), TRUTH):
            self.assertAlmostEqual(a, t, delta=0.03)

    def test_check_after_resync_is_not_self_referential(self):
        # a 0.2 s back-and-forth jitter must stay visible in the check; it used to read 0 ms every time
        jit = [t + (-0.2, 0.0, 0.2)[i % 3] for i, t in enumerate(TRUTH)]
        set_reference(TRUTH)
        out = B.resync("x", ST, D, caps_at(jit))
        med, n = B.sync_check("x", ST, D, out)
        self.assertGreaterEqual(n, 3)
        self.assertGreater(med, 150)

    def test_drift_fix_does_not_shift_by_reference_bias(self):
        # a constant 0.27 s lead of the second pass is its own bias, not caption drift: no early shift
        set_reference([t - 0.27 for t in TRUTH])
        out, med, n, fixed = B.realign_if_drift("x", ST, D, caps_at(TRUTH))[:4]
        self.assertFalse(fixed)
        for a, t in zip(starts(out), TRUTH):
            self.assertAlmostEqual(a, t, delta=0.03)

    def test_drift_fix_moves_a_misplaced_block(self):
        # captions of the whole clip 1.5 s late: a real misplacement, moved back next to the speech
        set_reference(TRUTH)
        out, med, n, fixed = B.realign_if_drift("x", ST, D, caps_at([t + 1.5 for t in TRUTH]))[:4]
        self.assertTrue(fixed)
        for a, t in zip(starts(out), TRUTH):
            self.assertAlmostEqual(a, t, delta=0.1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
