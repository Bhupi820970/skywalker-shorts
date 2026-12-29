"""Song bed: continuous from the start, no intro tiling, no restart at the montage, no loop of a short song."""
import os, sys, tempfile, unittest, subprocess
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import build2  # noqa: E402


def _tone_ramp(path, seconds, sr=48000):
    """A stereo file whose frequency rises steadily, so each second is unique and a restart is detectable."""
    t = np.arange(int(seconds * sr)) / sr
    f = 200.0 + 30.0 * t
    ph = 2 * np.pi * np.cumsum(f) / sr
    x = (0.3 * np.sin(ph)).astype(np.float32)
    raw = np.stack([x, x], 1).astype(np.float32).tobytes()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-", path],
                   input=raw, check=True)


def _inst_freq(x, sr=48000, win=0.5):
    """rough dominant frequency per window"""
    out = []
    w = int(win * sr)
    for i in range(0, len(x) - w + 1, w):
        seg = x[i:i + w, 0] * np.hanning(w)
        sp = np.abs(np.fft.rfft(seg))
        out.append(np.fft.rfftfreq(w, 1 / sr)[int(np.argmax(sp))])
    return np.array(out)


class SongBedContinuous(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.song = os.path.join(self.d, "song.wav")
        _tone_ramp(self.song, 120)

    def test_bed_follows_song_straight_through(self):
        sr = 48000
        n = int(46.0 * sr)
        mus = build2.song_bed(self.song, 0, n, sr, 2)
        self.assertEqual(len(mus), n)
        fr = _inst_freq(mus, sr)
        # frequency must rise monotonically across the whole edit: a restart or intro loop would drop it back
        jumps = np.diff(fr)
        self.assertTrue((jumps > -5).all(), f"song jumped backwards: {fr}")
        self.assertGreater(fr[-1], fr[0] + 1000)

    def test_start_second_respected(self):
        sr = 48000
        n = int(10 * sr)
        a = build2.song_bed(self.song, 0, n, sr, 2)
        b = build2.song_bed(self.song, 5, n, sr, 2)
        self.assertGreater(_inst_freq(b, sr)[2], _inst_freq(a, sr)[2] + 50)

    def test_short_song_is_not_looped(self):
        sr = 48000
        short = os.path.join(self.d, "short.wav")
        _tone_ramp(short, 12)
        n = int(30 * sr)
        orig = build2.longer_local_song
        build2.longer_local_song = lambda need, avoid=None: None
        try:
            mus = build2.song_bed(short, 0, n, sr, 2)
        finally:
            build2.longer_local_song = orig
        self.assertEqual(len(mus), n)
        fr = _inst_freq(mus[: int(12 * sr)], sr)
        self.assertTrue((np.diff(fr) > -5).all())
        tail = mus[int(12.5 * sr):]
        self.assertLess(float(np.abs(tail).max()), 1e-3, "short song was looped")

    def test_short_song_replaced_by_full_track(self):
        sr = 48000
        short = os.path.join(self.d, "short.wav")
        _tone_ramp(short, 12)
        n = int(30 * sr)
        orig = build2.longer_local_song
        build2.longer_local_song = lambda need, avoid=None: self.song
        try:
            mus = build2.song_bed(short, 0, n, sr, 2)
        finally:
            build2.longer_local_song = orig
        self.assertGreater(float(np.abs(mus[int(20 * sr):]).max()), 0.1)
        fr = _inst_freq(mus, sr)
        self.assertTrue((np.diff(fr) > -5).all())

    def test_no_intro_tiling_left_in_build(self):
        src = open(os.path.join(os.path.dirname(HERE), "scripts", "build2.py")).read()
        self.assertNotIn("np.tile(intro", src)
        self.assertNotIn("intro_dur", src)
        self.assertNotIn("np.tile(mus", src)


class PickerSkipsShort(unittest.TestCase):
    def test_short_detection(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
        import importlib
        tg = importlib.import_module("tg_songs")

        class F:
            def __init__(self, d): self.duration = d
        class M:
            def __init__(self, d): self.file = F(d); self.document = None
        self.assertTrue(tg.is_short(M(25)))
        self.assertFalse(tg.is_short(M(180)))
        self.assertFalse(tg.is_short(M(0)))
        msgs = [M(20), M(200), M(90)]
        self.assertEqual([m.file.duration for m in tg.full_only(msgs)], [200, 90])
        only_short = [M(20), M(30)]
        self.assertEqual([m.file.duration for m in tg.full_only(only_short)], [30])


if __name__ == "__main__":
    unittest.main()
