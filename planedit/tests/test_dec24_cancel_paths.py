"""Two cancel paths that dropped valid plan edits. Generic words only."""
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import build2 as B  # noqa: E402

SAFE = (120.0, 1210.0)     # allowed source range; >= 1210 is the ending zone
END_ZONE_T = 1235.0


def mk_words(text, t0, step=0.35):
    out, t = [], t0
    for tok in text.split():
        w = B.W(B.norm(tok).replace(" ", ""))
        w.raw = tok
        out.append((t, t + step - 0.05, w))
        t += step
    return out


class EndingZoneCredits(unittest.TestCase):
    def _bad(self, cards, flat, nf, src_t=END_ZONE_T, safe=SAFE):
        with mock.patch.object(B, "beat_bad_frames", lambda p, t0, t1, box: (cards, flat, nf)):
            return B.beat_is_bad("x.mp4", 10.0, 22.0, None, src_t, safe)

    def test_dark_story_shot_in_ending_zone_with_few_flat_frames_kept(self):
        self.assertFalse(self._bad(cards=0, flat=5, nf=36))
        self.assertFalse(self._bad(cards=2, flat=1, nf=36))

    def test_dark_story_shot_in_opening_zone_with_few_flat_frames_kept(self):
        self.assertFalse(self._bad(cards=0, flat=4, nf=30, src_t=60.0))

    def test_real_credits_beat_with_many_card_frames_in_ending_zone_rejected(self):
        self.assertTrue(self._bad(cards=20, flat=0, nf=36))

    def test_real_credits_beat_with_mostly_flat_frames_in_ending_zone_rejected(self):
        self.assertTrue(self._bad(cards=0, flat=30, nf=36))

    def test_real_credits_outside_zone_still_rejected(self):
        self.assertTrue(self._bad(cards=18, flat=0, nf=36, src_t=600.0))

    def test_very_start_logo_rule_kept(self):
        self.assertTrue(self._bad(cards=0, flat=1, nf=30, src_t=3.0))


class PlanTimeCut(unittest.TestCase):
    def test_speech_edges_around_plan_time(self):
        ws = mk_words("Earlier words said here.", 1180.0)
        ws += mk_words("We wait for the others before the gate opens. Then we move on together.", 1228.0)
        ws += mk_words("Much later a different line is spoken.", 1290.0)
        with mock.patch.object(B, "vwords", lambda src, a, b: [w for w in ws if a - 1 <= w[0] <= b + 1]):
            m = B.plan_time_block("s.mkv", [], 1229.0, [0.7, 1.5], 30.0)
        self.assertEqual(m["method"], "plan_time")
        self.assertAlmostEqual(m["st"], 1228.0 - 0.7, places=2)
        self.assertLessEqual(m["en"] - m["st"], 30.0)
        self.assertGreater(m["en"], 1231.0)
        self.assertLess(m["en"], 1280.0)            # never runs on into the later, different line
        self.assertTrue(m["caption"])
        self.assertEqual(m["caption"][0], "We")     # captions are the words spoken there
        self.assertNotIn("different", " ".join(m["caption"]))
        self.assertTrue(all(0 <= a <= m["en"] - m["st"] + 0.05 for a, _, _ in m["ws"]))

    def test_clip_length_limit_respected(self):
        ws = []
        t = 500.0
        for i in range(200):
            w = B.W("word%d" % i); w.raw = "word%d" % i
            ws.append((t, t + 0.3, w)); t += 0.35
        with mock.patch.object(B, "vwords", lambda src, a, b: ws):
            m = B.plan_time_block("s.mkv", [], 505.0, [0.7, 1.5], 20.0)
        self.assertLessEqual(m["en"] - m["st"], 20.0 + 1e-6)

    def test_no_speech_at_plan_time_cuts_from_plan_time(self):
        far = mk_words("Far away line.", 100.0)
        with mock.patch.object(B, "vwords", lambda src, a, b: far):
            m = B.plan_time_block("s.mkv", [], 1229.0, [0.7, 1.5], 24.0)
        self.assertEqual(m["method"], "plan_time")
        self.assertAlmostEqual(m["st"], 1229.0, places=2)
        self.assertAlmostEqual(m["en"], 1253.0, places=2)

    def test_embedded_subtitle_audio_uses_cue_edges_at_plan_time(self):
        L = [(1100.0, 1102.0, "Other line."), (1228.5, 1231.0, "We wait for the others."),
             (1231.4, 1234.0, "Before the gate opens."), (1290.0, 1292.0, "Later line.")]
        m = B.plan_time_block("s.mkv", L, 1229.0, [0.7, 1.5], 30.0, esub=True)
        self.assertEqual(m["method"], "plan_time")
        self.assertAlmostEqual(m["st"], 1228.5 - 0.7, places=2)
        self.assertIn("gate", m["caption"])
        self.assertNotIn("Later", m["caption"])

    def test_caller_uses_plan_time_only_when_plan_has_time(self):
        src = open(os.path.join(ROOT, "scripts", "build2.py")).read()
        i = src.index('log("M:x:nf"); continue')
        before = src[i - 900:i]
        self.assertIn("plan_time_block(", before)
        self.assertIn('R.ts(s["approx_time"]) if s.get("approx_time") else None', before)


if __name__ == "__main__":
    unittest.main()
