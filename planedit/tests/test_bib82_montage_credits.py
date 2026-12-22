"""Montage must never contain end credits, credit drawings or title cards."""
import os, subprocess, sys, tempfile, unittest
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import build2 as B  # noqa: E402


def credit_drawing(seed=0):
    """Dark flat drawn background with thin reddish credit text (illustrated end credits)."""
    rng = np.random.default_rng(seed)
    img = np.zeros((90, 160, 3), np.uint8); img[:] = (50, 48, 54)
    for y in range(10, 80, 14):                      # faint blueprint lines
        img[y:y + 1, 8:150] = (70, 66, 72)
    for x in range(20, 150, 25):
        img[8:82, x:x + 1] = (70, 66, 72)
    for i in range(3):                              # red credit text rows
        y = 30 + i * 9
        for x in range(50, 110, 4):
            img[y:y + 3, x:x + 2] = (120, 40, 40)
    img = np.clip(img.astype(int) + rng.integers(-2, 3, img.shape), 0, 255).astype(np.uint8)
    return img


def silhouette_card():
    img = np.zeros((90, 160, 3), np.uint8); img[:] = (215, 212, 205)
    img[20:90, 60:100] = (25, 25, 25)
    for y in range(0, 90, 18):
        img[y:y + 1, :] = (170, 168, 162)
    return img


def scene_frame(seed=1, muted=False):
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 1, 90)[:, None]; x = np.linspace(0, 1, 160)[None, :]
    img = np.zeros((90, 160, 3), np.float32)
    img[..., 0] = 60 + 150 * x; img[..., 1] = 90 + 80 * y; img[..., 2] = 140 - 90 * x
    img[50:85, 40:80] = (40, 35, 30)
    if muted:
        g = img.mean(axis=2, keepdims=True); img = g + (img - g) * 0.35
    img += rng.normal(0, 3, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def write_video(path, parts, fps=10):
    """parts: [(frame, seconds)] -> mp4"""
    raw = b"".join(f.tobytes() * int(round(s * fps)) for f, s in parts)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "160x90", "-r", str(fps),
                    "-i", "-", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", path], input=raw, check=True)


class CreditFrames(unittest.TestCase):
    def test_credit_drawings_and_cards_detected(self):
        self.assertTrue(B.credit_card_frame(credit_drawing()))
        self.assertTrue(B.credit_card_frame(silhouette_card()))
        self.assertTrue(B.credit_card_frame(np.zeros((90, 160, 3), np.uint8)))

    def test_real_footage_not_flagged(self):
        self.assertFalse(B.credit_card_frame(scene_frame()))
        self.assertFalse(B.credit_card_frame(scene_frame(muted=True)))


class SourceShots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.src = os.path.join(cls.d, "src.mp4")
        # 0-6 s scene, 6-8 s silhouette transition, 8-16 s credit drawings
        write_video(cls.src, [(scene_frame(1), 3), (scene_frame(2), 3), (silhouette_card(), 2),
                              (credit_drawing(1), 4), (credit_drawing(2), 4)])

    def test_source_shot_check(self):
        self.assertFalse(B.shot_credit_card(self.src, 1.0, 1.0))
        self.assertFalse(B.shot_credit_card(self.src, 4.0, 1.0))
        self.assertTrue(B.shot_credit_card(self.src, 6.2, 1.0))
        self.assertTrue(B.shot_credit_card(self.src, 9.0, 1.5))
        self.assertTrue(B.shot_credit_card(self.src, 13.0, 1.5))


class RenderedMontage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()

    def _canvas(self, name, montage_parts):
        """Vertical canvas: blurred-looking bars, landscape picture in the middle (like the output edit)."""
        path = os.path.join(self.d, name)
        parts = [(scene_frame(3), 4.0)] + montage_parts
        raw = b""
        for f, s in parts:
            pic = np.repeat(np.repeat(f, 2, axis=0), 2, axis=1)          # 180x320
            cv = np.full((640, 320, 3), 90, np.uint8)
            cv[230:410, :] = pic
            raw += cv.tobytes() * int(round(s * 10))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "320x640", "-r", "10",
                        "-i", "-", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", path], input=raw, check=True)
        return path

    # layout box is stored in canvas pixels (2160x3840): picture 230..410 of 640 -> 1380..2460 of 3840
    box = [0, 1380, 2160, 1080]

    def test_montage_with_credits_is_caught(self):
        p = self._canvas("bad.mp4", [(credit_drawing(1), 3.0), (scene_frame(4), 0.6), (credit_drawing(2), 3.0)])
        n = B.montage_credits_in_render(p, 4.0, 10.6, self.box)
        self.assertIsNotNone(n); self.assertGreater(n, 0)

    def test_clean_montage_passes(self):
        p = self._canvas("good.mp4", [(scene_frame(4), 3.0), (scene_frame(5), 3.0)])
        self.assertEqual(B.montage_credits_in_render(p, 4.0, 10.0, self.box), 0)

    def test_dialogue_part_not_checked_as_montage(self):
        p = self._canvas("bad2.mp4", [(credit_drawing(1), 4.0)])
        self.assertEqual(B.montage_credits_in_render(p, 0.0, 3.9, self.box), 0)


class Wiring(unittest.TestCase):
    def test_no_fallback_without_credits_check(self):
        with open(B.__file__) as fh:
            src = fh.read()
        self.assertNotIn("montage_local_pick(k, d, lock_win, used_iv, anchor=anchor, ok=None)", src)
        self.assertIn("if t is None:\n                        continue", src)
        self.assertIn('QA["montage_span"]', src)

    def test_final_qa_fails_montage_credits(self):
        import render as R
        with open(R.__file__) as fh:
            src = fh.read()
        self.assertIn('montage_credits_in_render', src)
        self.assertIn('_fail("montagecredits")', src)

    def test_locked_pick_returns_none_when_scene_has_no_clean_spot(self):
        win = (0, 900.0, 1100.0, 850.0, 1150.0)
        self.assertIsNone(B.montage_local_pick(0, 1.0, win, [], anchor=1000.0, ok=lambda c: False))


if __name__ == "__main__":
    unittest.main()
