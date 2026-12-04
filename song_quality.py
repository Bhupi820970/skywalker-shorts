"""Song quality gate (BiBi Dec 4 14:08, run 47290970787: "last m ringtoon").

What that video really had at the end: the chosen comedy-list track "GOOFY AHH BEAT" (Shmovin, hype_83.mp3) - a
meme beat whose hook is a pure ~5.3 kHz beep that repeats like a phone ringtone, plus whistle-like pure notes
(560-1400 Hz) that poked through the ducked music between the few spoken words. Nothing in the pipeline looked at
what a song SOUNDS like, so Gemini's "goofy, meme-worthy" pick shipped.

Two checks, the song files and lists are never deleted or edited:
  * meme_title(): meme / ringtone / sound-effect titles are not offered to Gemini (they are not real songs);
  * ringtone_like(): the audio itself - a single high pure tone (>= 4 kHz, one narrow peak carrying a clear share of
    the whole sound) that keeps repeating. Calibrated on the songs-bank: hype_83 peaks at 0.46-0.53 of 0.1s frames
    in a 6s window, every real song tested (phonk, orchestral, EDM, piano, pop) stays <= 0.05.
The verdict is cached per file in config/song_tags.json ("ringtone": true/false) so each song is analysed once.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

MEME_RX = re.compile(r"\b(goofy|ahh+|meme|memes|ringtone|ring\s*tone|notification|sound\s*effects?|sfx|beep|"
                     r"phone\s*ring|vine\s*boom|bruh)\b", re.I)
BEEP_FMIN = 4000.0          # a ringtone beep / chirp lives up here; piano / voices / synth leads mostly below
BEEP_SHARE = 0.02           # the narrow peak holds >= 2% of ALL the sound in the frame (clearly audible)
BEEP_PURITY = 0.6           # ... and >= 60% of everything above 4 kHz (a pure tone, not cymbals / hiss)
WINDOW_S, HOP_S = 6.0, 2.0  # sliding window (~ the montage after the drop)
RINGTONE_MAX = 0.15         # beep frames in any 6s window above this -> ringtone-like


def meme_title(entry: dict | None) -> bool:
    e = entry or {}
    return bool(MEME_RX.search(f"{e.get('title') or ''} {e.get('artist') or ''}")) or \
        "memes india" in str(e.get("artist") or "").lower()


def _load(path: Path, sr: int = 22050, start: float = 0.0, dur: float | None = None):
    import numpy as np
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}"] + (["-t", f"{dur:.3f}"] if dur else []) + \
          ["-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=300).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0, sr


def beep_fraction(x, sr: int) -> float:
    """Share of audible 0.1s frames whose sound is dominated by one pure tone >= BEEP_FMIN."""
    import numpy as np
    n = int(sr * 0.1)
    if len(x) < n:
        return 0.0
    f = np.fft.rfftfreq(n, 1 / sr)
    hb = (f >= BEEP_FMIN) & (f <= 9500)
    win = np.hanning(n)
    frames = hits = 0
    for i in range(0, len(x) - n + 1, n):
        p = np.abs(np.fft.rfft(x[i:i + n] * win)) ** 2
        tot = p.sum() + 1e-12
        if 10 * np.log10(tot / n + 1e-12) < -60:
            continue
        frames += 1
        h = p[hb]
        k = int(np.argmax(h))
        pk = h[max(0, k - 2):k + 3].sum()
        if pk / tot >= BEEP_SHARE and pk / (h.sum() + 1e-12) > BEEP_PURITY:
            hits += 1
    return hits / frames if frames else 0.0


def ringtone_score(x, sr: int) -> float:
    """Highest beep fraction of any WINDOW_S window."""
    n, hop = int(WINDOW_S * sr), int(HOP_S * sr)
    if len(x) <= n:
        return beep_fraction(x, sr)
    return max(beep_fraction(x[i:i + n], sr) for i in range(0, len(x) - n + 1, hop))


def ringtone_like(path: Path, start: float = 0.0, dur: float | None = None) -> tuple[bool, float]:
    x, sr = _load(Path(path), start=start, dur=dur)
    sc = ringtone_score(x, sr)
    return sc > RINGTONE_MAX, round(float(sc), 3)
