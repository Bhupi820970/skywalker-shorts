"""BiBi Dec 21: Option 1 bold captions, whole-film dialogue search without a blind fallback, 25 s minimum. Skywalker also
always uses the blurred video background and the publisher never posts an edit shorter than 25 s.
Run: python3 -m pytest -q tests/test_bib63_rules.py   (no network, no models)."""
import os, re, sys, tempfile, unittest
from types import SimpleNamespace as NS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "a" * 44)
import build2 as B  # noqa: E402
import kw_caps as KW  # noqa: E402
import render as R  # noqa: E402

B.log = lambda *a, **k: None
B.note = lambda *a, **k: None
R.log = lambda *a, **k: None
R.note = lambda *a, **k: None


class OptionOneCaptions(unittest.TestCase):
    def test_static_bold_font_is_shipped(self):
        self.assertEqual(KW.FONT_NAME, "PFD700")
        self.assertTrue(os.path.exists(KW.FONT_FILE), KW.FONT_FILE)
        data = open(KW.FONT_FILE, "rb").read()
        n = int.from_bytes(data[4:6], "big")
        tags = {data[12 + 16 * i:16 + 16 * i] for i in range(n)}
        self.assertNotIn(b"fvar", tags)          # static cut: libass draws the real Bold 700 shapes
        self.assertIn(b"glyf", tags)

    def test_settings_size_outline_blur_shadow(self):
        words = [{"t0": 0.0, "t1": 0.3, "word": "one"}, {"t0": 0.3, "t1": 0.6, "word": "small"},
                 {"t0": 0.6, "t1": 1.2, "word": "step"}]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.ass")
            q = KW.build(words, p, (0, 1337, 2160, 1033), (0, 1033), lambda t: [], {}, 2160, 3840, fx="minimal_pro", side_clear=300)
            ass = open(p).read()
        self.assertEqual(q["font_px"], 112)
        self.assertTrue(q["layout_qa"]["ok"])
        ev = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
        self.assertTrue(ev)
        for l in ev:
            self.assertIn("\\fnPFD700\\b0\\fs112", l)
            self.assertIn("\\bord3\\blur1\\shad3\\3c&H000000&\\4c&H000000&\\3a&H40&\\4a&H70&", l)
            self.assertNotIn("\\b1", l)
        style = [l for l in ass.splitlines() if l.startswith("Style: Txt,")][0].split(",")
        self.assertEqual(style[1], "PFD700")
        self.assertEqual(style[7], "0")         # no faux bold on top of the bold cut
        for r in q["chunks"]:                    # bottom band of the picture, never above its middle
            self.assertGreater(r["y"], 1337 + 1033 * 0.6)
            self.assertLess(r["y"], 1337 + 1033)


class W(str):
    @property
    def raw(self): return str(self)


class WholeFilmSearch(unittest.TestCase):
    L = [(float(i * 6), float(i * 6 + 4), f"filler line number {i} about nothing much") for i in range(1000)]

    def _subs(self, at, text):
        L = list(self.L)
        i = int(at // 6)
        L[i] = (float(i * 6), float(i * 6 + 4), text)
        return L

    def test_found_far_from_planned_time(self):
        L = self._subs(1830, "Write the number down on that card for me.")
        c = B.sub_cands(L, "Write the number down on that card for me", ap=3000.0)
        self.assertTrue(c)
        best = max(c, key=lambda x: x[0])
        self.assertAlmostEqual(L[best[1]][0], 1830 - 1830 % 6, delta=0.01)

    def test_small_wording_difference_still_found(self):
        L = self._subs(900, "Hand me that damn ledger right here, go ahead.")
        c = B.sub_cands(L, "Hand me that ledger right here", ap=None)
        self.assertTrue(c and max(x[0] for x in c) >= 72)

    def test_strong_far_match_beats_weak_near_match(self):
        L = self._subs(4200, "Nobody leaves this room until the deal is signed.")
        i = int(1200 // 6); L[i] = (float(i * 6), float(i * 6 + 4), "Nobody leaves this room until the door is fixed.")
        c = B.sub_cands(L, "Nobody leaves this room until the deal is signed", ap=1200.0)
        best = max(c, key=lambda x: x[0])
        self.assertAlmostEqual(L[best[1]][0], 4200 - 4200 % 6, delta=0.01)

    def test_no_blind_fallback_near_planned_time(self):
        rnd = "sounds fair enough to me so we keep going with the plan tonight".split()
        words = [(1000.0 + 0.4 * j, 1000.3 + 0.4 * j, W(w)) for j, w in enumerate(rnd * 6)]
        old = B.vwords
        B.vwords = lambda src, a, b, *k, **kw: [w for w in words if a <= w[0] <= b]
        try:
            m = B.relaxed_or_fallback("x.mp4", "Write the number down on that card for me",
                                      "Exactly what I needed my friend", 1010.0, [0.2, 0.35], 24)
        finally:
            B.vwords = old
        self.assertIsNone(m.get("st"))
        self.assertFalse(m.get("verified"))
        self.assertNotEqual(m.get("method"), "clean_fallback_pm20")
        src = open(B.__file__).read()
        self.assertNotIn("clean_fallback_pm20", src)


class MinimumLength(unittest.TestCase):
    def test_render_under_25s_fails_qa(self):
        self.assertEqual(R.MIN_FINAL_SEC, 25.0)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "o.mp4")
            open(p, "wb").write(b"\0" * 200 * 1024)
            for dur in (13.8, 18.5, 24.9):
                info = {"streams": [{"codec_type": "video", "width": 2160, "height": 3840}, {"codec_type": "audio"}],
                        "format": {"duration": str(dur)}}
                with self.assertRaises(R.FinalQAFailError) as e:
                    R.final_qa_check(p, {}, {}, info)
                self.assertIn("dur", str(e.exception))


class BlurBackground(unittest.TestCase):
    def test_blur_is_default_even_if_plan_says_black(self):
        os.environ.pop("SKY_BACKGROUND", None)
        self.assertEqual(B.bg_mode({"background": "black"}), "blur")
        self.assertEqual(B.bg_mode({}), "blur")

    def test_black_only_when_switched_off_for_tests(self):
        os.environ["SKY_BACKGROUND"] = "black"
        try:
            self.assertEqual(B.bg_mode({"background": "blur"}), "black")
        finally:
            os.environ.pop("SKY_BACKGROUND", None)

    def test_both_render_paths_use_it(self):
        src = open(B.__file__).read()
        self.assertEqual(src.count('if bg_mode(plan) == "blur" else'), 2)
        self.assertNotIn('plan.get("background") == "blur"', src)
        self.assertIn("boxblur=24:3,eq=brightness=-0.14:saturation=0.80:contrast=0.95", src)

    def test_plan_normalize_sets_blur(self):
        src = open(os.path.join(ROOT, "scripts", "plan_tools.py")).read()
        self.assertIn('"background": "blur"', src)


class PublisherSkipsShort(unittest.TestCase):
    def setUp(self):
        import final4k_publish as P
        from datetime import datetime, timedelta, timezone
        self.P = P
        self.since = datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc)
        self.mk = lambda i, dur: NS(id=i, date=self.since + timedelta(minutes=i), video=None,
                                    document=NS(mime_type="video/mp4", attributes=[NS(duration=dur)]), message="", file=None)

    def test_short_videos_marked_skipped_never_picked(self):
        st = {}
        m = self.P.pick_next([self.mk(3, 13.8), self.mk(4, 18.5), self.mk(5, 38.0)], st, self.since)
        self.assertEqual(m.id, 5)
        self.assertEqual(set(st["skipped"]), {"3", "4"})
        self.assertIsNone(self.P.pick_next([self.mk(3, 13.8), self.mk(4, 18.5)], st, self.since))

    def test_unknown_duration_checked_after_download(self):
        src = open(self.P.__file__).read()
        self.assertIn("probe_duration(tmp)", src)
        self.assertEqual(self.P.MIN_POST_SEC, 25.0)


if __name__ == "__main__":
    unittest.main()
