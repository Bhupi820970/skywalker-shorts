"""BiBi Dec 20: dark / muddy shots get a smooth capped lift, normal and bright shots are left exactly as they are.
Run: python3 -m pytest -q tests/test_auto_light.py"""
import os, shutil, subprocess, sys, tempfile, unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import auto_light as AL  # noqa: E402


class DarkLift(unittest.TestCase):
    def test_bright_and_normal_untouched(self):
        for y in (65, 70, 90, 140, 220):
            self.assertEqual(AL.dark_lift(y), "")
        frame = np.full((32, 32), 120, np.uint8)
        self.assertTrue(np.array_equal(AL.apply_lift(frame), frame))

    def test_dark_gets_bounded_lift(self):
        f = AL.dark_lift(40)
        self.assertTrue(f.startswith(",eq=gamma="))
        g = float(f.split("gamma=")[1].split(":")[0]); b = float(f.split("all='0/")[1].split(" ")[0])
        self.assertTrue(1.15 <= g <= 1.35 and 0.03 <= b <= 0.08)
        deep = AL.dark_lift(5)
        self.assertIn("gamma=1.350", deep); self.assertIn("0/0.080 1/1", deep)

    def test_lift_grows_smoothly_with_darkness(self):
        gs = [float(AL.dark_lift(y).split("gamma=")[1].split(":")[0]) for y in (64, 55, 45, 35, 25)]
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


if __name__ == "__main__":
    unittest.main()
