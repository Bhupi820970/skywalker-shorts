"""BiBi Dec 20: plan layout.top_bar_text -> white top hook bar with the bold black savage hook, sitting right on top
of the landscape picture (never over it, never over the corner logo), on normal AND exact-copy edits.
Run: python3 -m pytest -q tests/test_top_hook_wiring.py"""
import os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "a" * 44)
import build2 as B  # noqa: E402
import common as _C  # noqa: E402
_old_root = _C.ROOT; _C.ROOT = ROOT       # another test module may point common.ROOT at a temp dir
sys.modules.pop("plan_tools", None)
import plan_tools as PT  # noqa: E402
_C.ROOT = _old_root

B.log = lambda *a, **k: None
B.note = lambda *a, **k: None


def v2_plan(**lay):
    return {"job_id": "x_2026-12-20", "history_key": "x|2000|y", "title": "Example", "content_type": "movie", "year": 2000,
            "layout": {"frame_mode": "landscape", "background": "black", **lay},
            "sources": [{"id": "main", "search_query": "Example", "season": None, "episode": None}],
            "audio": {"song_id": "m44", "song_start_sec": 0},
            "timeline": [{"type": "dialogue_clip", "order": 1, "source_id": "main", "dialogue_start": "Hello there.",
                          "dialogue_end": "Goodbye.", "approx_time": "00:10:00"}]}


class TopHook(unittest.TestCase):
    def test_plan_field_reaches_renderer(self):
        p = PT.validate(v2_plan(top_bar_text="HE NEVER MISSES"))
        self.assertEqual(p["top_hook"]["text"], "HE NEVER MISSES")
        self.assertIsNone(PT.validate(v2_plan())["top_hook"])
        self.assertEqual(PT.validate(v2_plan(top_hook_text="ALT FIELD"))["top_hook"]["text"], "ALT FIELD")

    def test_hook_sits_on_top_of_picture_and_logo_stays_inside(self):
        with tempfile.TemporaryDirectory() as d:
            old = B.WORK; B.WORK = d
            try:
                png, hh = B.make_hook({"top_hook": {"text": "HE NEVER MISSES. NOT ONCE."}})
            finally:
                B.WORK = old
            self.assertTrue(png and os.path.exists(png) and hh > 100)
            from PIL import Image
            im = Image.open(png).convert("RGB")
            self.assertEqual(im.width, B.CW)
            self.assertEqual(im.getpixel((5, 5)), (255, 255, 255))          # white bar
            import numpy as np
            dark = int((np.asarray(im).sum(axis=2) < 120).sum())
            self.assertGreater(dark, 2000)                                   # bold black text
            L = B.layout_for("letterbox", bar=hh)
            self.assertGreaterEqual(L["by"], hh)
            lg = {"png": "logo.png", "x": 44, "y": L["by"] + L["bh"] - 98, "w": 347, "h": 70}
            ins, f, out = B.overlay_chain(L, png, hh, lg)
            self.assertIn(f"overlay=0:{L['by'] - hh}:shortest=1", f)             # bar bottom edge == picture top edge
            self.assertIn(f"overlay=44:{lg['y']}:format=auto", f)
            self.assertEqual(out, "c2hl")
            self.assertEqual(ins.count("-i"), 2)
            self.assertGreater(lg["y"], L["by"] + hh)                          # logo far below the hook bar

    def test_no_hook_no_overlay(self):
        self.assertEqual(B.make_hook({}), (None, 0))
        ins, f, out = B.overlay_chain(B.layout_for("letterbox"), None, 0, None)
        self.assertEqual((ins, f, out), ([], "", "c2"))


if __name__ == "__main__":
    unittest.main()
