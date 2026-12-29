"""BiBi Dec 20: dark / muddy shots get a smooth capped lift, normal and bright shots are left exactly as they are.
Dec 24: the lift must not raise the black level (no grey / whitish haze over the picture).
Run: python3 -m pytest -q tests/test_auto_light.py"""
import os, re, shutil, subprocess, sys, tempfile, unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import auto_light as AL  # noqa: E402

GRADE = "eq=contrast=1.07:saturation=1.03:gamma=1.02,colorbalance=rs=-0.03:bs=0.04:rm=-0.015:bm=0.02:rh=0.0:bh=0.01"


def _points(f):
    s = re.search(r"curves=all='([^']+)'", f).group(1)
    return [tuple(float(v) for v in p.split("/")) for p in s.split()]


class DarkLift(unittest.TestCase):
    def test_bright_and_normal_untouched(self):
        for y in (65, 70, 90, 140, 220):
            self.assertEqual(AL.dark_lift(y), "")
        frame = np.full((32, 32), 120, np.uint8)
        self.assertTrue(np.array_equal(AL.apply_lift(frame), frame))

    def test_dark_gets_bounded_lift(self):
        f = AL.dark_lift(40)
        self.assertTrue(f.startswith(",curves=all='"))
        pts = _points(f)
        self.assertEqual(pts[0], (0.0, 0.0))
        self.assertGreater(pts[4][1], pts[4][0] + 0.05)          # shadows / mids are lifted
        deep = _points(AL.dark_lift(5)); mild = _points(AL.dark_lift(60))
        self.assertGreater(deep[4][1], mild[4][1])                # darker clip -> stronger lift

    def test_lift_never_raises_black_level(self):
        for y in (64, 55, 45, 35, 25, 10, 0):
            f = AL.dark_lift(y)
            self.assertNotIn("gamma=", f)
            pts = _points(f)
            self.assertEqual(pts[0], (0.0, 0.0))
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            self.assertEqual(xs, sorted(xs)); self.assertEqual(ys, sorted(ys))
            self.assertLessEqual(pts[1][1], 0.10)                 # near-black stays near black
        black = np.zeros((16, 16, 3), np.uint8)
        self.assertEqual(int(AL.apply_lift(black, mean_y=20).max()), 0)

    def test_lift_grows_smoothly_with_darkness(self):
        gs = [_points(AL.dark_lift(y))[4][1] for y in (64, 55, 45, 35, 25)]
        self.assertEqual(gs, sorted(gs))

    def test_dark_frame_brighter_highlights_not_clipped(self):
        rng = np.random.default_rng(1)
        frame = np.clip(rng.normal(35, 18, (64, 64)), 0, 255).astype(np.uint8)
        frame[0, :8] = 235                                     # a highlight
        out = AL.apply_lift(frame)
        self.assertGreater(out.mean(), frame.mean() + 12)
        self.assertLess(out.mean(), 120)
        self.assertLess(int(out[0, 0]), 255)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg missing")
    def test_ffmpeg_filter_really_brightens(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "dark.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x262626:s=320x180:d=1", "-pix_fmt", "yuv420p", src], check=True)
            y0 = AL.mean_luma(src, 0, 1)
            self.assertLess(y0, 65)
            y1 = AL.mean_luma(src, 0, 1, AL.dark_lift(y0))
            self.assertGreater(y1, y0 + 10)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg missing")
    def test_ffmpeg_black_stays_black_after_grade_and_lift(self):
        """A pure black patch through the default grade + the strongest dark lift stays black (was ~30 = grey haze)."""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "black.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x180:d=1", "-pix_fmt", "yuv420p", src], check=True)
            for y in (60, 40, 20, 5):
                raw = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-frames:v", "1", "-vf",
                                      f"{GRADE}{AL.dark_lift(y)},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
                self.assertTrue(raw)
                self.assertLessEqual(float(np.frombuffer(raw, np.uint8).mean()), 4.0, f"black lifted for mean {y}")


if __name__ == "__main__":
    unittest.main()
