"""BiBi Dec 20: approved small extra-transparent SKYWALKER mark, bottom-left inside the picture, clear of captions.
Run: python3 -m pytest -q tests/test_logo_mark.py"""
import os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import logo_mark as LM  # noqa: E402
import kw_caps as KW  # noqa: E402


class LogoMark(unittest.TestCase):
    def test_small_and_transparent(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.png"); w, h = LM.make(p, 2160)
            im = Image.open(p)
            self.assertEqual(im.mode, "RGBA")
            self.assertLess(w, 2160 * 0.20); self.assertLess(h, 3840 * 0.025)
            self.assertLessEqual(im.getchannel("A").getextrema()[1], int(255 * 0.45))   # never solid

    def test_bottom_left_inside_picture(self):
        bx, by, bw, bh = 0, 1312, 2160, 1216
        w, h = 348, 70
        x, y = LM.position(bx, by + bh, w, h, 2160)
        self.assertEqual(x, 116)
        self.assertEqual(y, by + bh - h - 76)
        self.assertGreater(y, by + bh * 0.85)

    def test_captions_never_cover_mark(self):
        bx, by, bw, bh = 0, 1312, 2160, 1216
        w, h = 348, 70
        x, y = LM.position(bx, by + bh, w, h, 2160)
        clear = LM.caption_side_clear(bx, x, w, 2160)
        words = [{"t0": i * 0.3, "t1": i * 0.3 + 0.25, "word": t} for i, t in
                 enumerate("EXTRAORDINARILY UNBELIEVABLE MISUNDERSTANDINGS EVERYWHERE".split())]
        with tempfile.TemporaryDirectory() as d:
            q = KW.build(words, os.path.join(d, "c.ass"), (bx, by, bw, bh), (0, bh), lambda t: [], {}, 2160, 3840,
                         side_clear=clear)
        for r in q["chunks"]:
            self.assertGreaterEqual(r["x"] - r["w"] / 2, x + w)


if __name__ == "__main__":
    unittest.main()
