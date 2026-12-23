"""BiBi Dec 24: final credits / intro / logo / trailer guard -- dialogue repair, Gemini detection, exact-copy plans."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build2 as B          # noqa: E402
import ai_scene_finder as A  # noqa: E402

SAFE = lambda k: (90.0, 5000.0)
SLEN = lambda s: 6000.0


def _mb(t=500.0):
    return {"k": 0, "t": t, "d": 1.0, "t0": 10.0, "t1": 11.0}


def _db(src_t=300.0):
    return {"k": 0, "src_t": src_t, "t0": 0.0, "t1": 5.0, "dur": 5.0, "text": "planned opening line here"}


class VisionLabels(unittest.TestCase):
    def test_parse_labels(self):
        ans = {"tiles": {"D0": {"label": "logo", "confidence": 0.9}, "M0": {"label": "scene", "confidence": 0.9},
                         "M1": {"label": "credits", "confidence": 0.4}, "X9": {"label": "intro"}}}
        r = A.parse_footage_guard(ans, ["D0", "M0", "M1"])
        self.assertTrue(r["D0"]["bad"])
        self.assertFalse(r["M0"]["bad"])
        self.assertFalse(r["M1"]["bad"])          # unsure -> not flagged (no false positive)
        self.assertNotIn("X9", r)
        self.assertIsNone(A.parse_footage_guard({"bad": []}, ["D0"]))

    def test_no_keys_returns_none(self):
        with mock.patch.object(A, "keys", lambda env=None: {"gemini": []}):
            self.assertIsNone(A.classify_footage_with_vision([("D0", __file__)]))


class GeminiDetection(unittest.TestCase):
    def test_colourful_logo_flagged_by_vision_even_if_pixels_clean(self):
        mb = _mb()
        state = {"bad": True}
        labels = lambda items: {"M0": {"label": "logo", "confidence": 0.95, "bad": True}} if state["bad"] else \
            {"M0": {"label": "scene", "confidence": 0.95, "bad": False}}
        picks = []
        def recut(mb_, nk, nt):
            mb_["t"] = nt; picks.append(nt)
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: labels(None)), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: False), \
             mock.patch.object(B, "collect_montage_replacements", lambda *a, **k: [(0, 530.0)]), \
             mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            out = B.guard_final_footage("x.mp4", {}, {0: "s"}, [], [mb], None, [], SAFE, SLEN, None, recut,
                                        lambda: state.update(bad=False))
        self.assertEqual(picks, [530.0])
        self.assertTrue(out["vision"])

    def test_vision_scene_overrides_pixel_false_positive(self):
        mb = _mb()
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: {"M0": {"label": "scene", "confidence": 0.9, "bad": False}}), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: True):
            out = B.guard_final_footage("x.mp4", {}, {0: "s"}, [], [mb], None, [], SAFE, SLEN, None,
                                        lambda *a: None, lambda: None)
        self.assertEqual(out["bad_montage"], [])

    def test_vision_unavailable_falls_back_to_pixels(self):
        mb = _mb()
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: True), \
             mock.patch.object(B, "collect_montage_replacements", lambda *a, **k: []):
            with self.assertRaises(RuntimeError):
                B.guard_final_footage("x.mp4", {}, {0: "s"}, [], [mb], None, [], SAFE, SLEN, None,
                                      lambda *a: None, lambda: None)

    def test_vision_exception_does_not_crash(self):
        def boom(*a, **k):
            raise ValueError("x")
        with mock.patch.object(B, "extract_shot_strip", boom):
            self.assertIsNone(B.guard_vision_labels("x.mp4", [], [_mb()], None, classify=lambda i: {}))


class DialogueRepair(unittest.TestCase):
    def test_bad_dialogue_is_fixed_with_same_dialogue(self):
        db = _db()
        state = {"bad": True}
        recuts = []
        def drecut(db_, nk, nt):
            db_["src_t"] = nt; recuts.append((nk, nt))
        def rerender():
            state["bad"] = False
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda p, t0, t1, box, src_t=None, safe=None: state["bad"]):
            out = B.guard_final_footage("x.mp4", {}, {0: "s"}, [db], [], None, [], SAFE, SLEN, None,
                                        lambda *a: None, rerender, dlg_recut_fn=drecut,
                                        dlg_find_fn=lambda db_, d: (0, 812.0))
        self.assertEqual(recuts, [(0, 812.0)])
        self.assertEqual(out["bad_dialogue"], [])

    def test_bad_dialogue_without_same_dialogue_fails_for_next_file(self):
        db = _db()
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: True):
            with self.assertRaises(RuntimeError) as cm:
                B.guard_final_footage("x.mp4", {}, {0: "s"}, [db], [], None, [], SAFE, SLEN, None,
                                      lambda *a: None, lambda: None, dlg_recut_fn=lambda *a: None,
                                      dlg_find_fn=lambda db_, d: None)
        self.assertIn("credits/intro/trailer footage remains", str(cm.exception))

    def test_finder_only_uses_same_planned_line(self):
        L = [(100.0, 102.0, "planned opening line here"), (800.0, 802.0, "planned opening line here"),
             (400.0, 402.0, "something completely different")]
        db = _db(99.7)
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: L, [], 5.0, audio_check=lambda k, t, d: True)
            self.assertIsNotNone(got)
            self.assertAlmostEqual(got[1], 799.7, places=1)
            # audio check rejects -> nothing picked (never a random nearby scene)
            self.assertIsNone(B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: L, [], 5.0,
                                                            audio_check=lambda k, t, d: False))
            # no planned text -> nothing picked
            self.assertIsNone(B.find_clean_dialogue_footage(dict(db, text=""), {0: "s"}, lambda k: L, [], 5.0))
            # vision says the spot is a logo -> not picked
            self.assertIsNone(B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: L, [], 5.0,
                                                            audio_check=lambda k, t, d: True,
                                                            vision_ok=lambda k, t, d: False))


class ExactCopyPlans(unittest.TestCase):
    def test_exact_plan_is_checked_and_montage_fixed_same_length(self):
        mb = _mb()
        state = {"bad": True}
        picks = []
        def recut(mb_, nk, nt):
            mb_["t"] = nt; picks.append((nt, mb_["d"]))
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: state["bad"]), \
             mock.patch.object(B, "collect_montage_replacements", lambda *a, **k: [(0, 540.0)]), \
             mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            out = B.guard_final_footage("x.mp4", {"exact_cuts": [{}]}, {0: "s"}, [], [mb], None, [], SAFE, SLEN, None,
                                        recut, lambda: state.update(bad=False))
        self.assertTrue(out["checked"])
        self.assertTrue(out["exact"])
        self.assertEqual(picks, [(540.0, 1.0)])

    def test_exact_build_calls_guard(self):
        import inspect
        src = inspect.getsource(B.build_exact)
        self.assertIn("guard_final_footage(", src)
        self.assertIn("dlg_recut_fn=_xrecut_dialogue", src)


if __name__ == "__main__":
    unittest.main()
