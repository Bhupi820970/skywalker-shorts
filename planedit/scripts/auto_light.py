"""Auto light for dark / muddy scenes (BiBi Dec 20): measure the graded picture's mean luma and lift only the
clips that are really dark, smoothly and with a cap, so night/indoor scenes stay readable and bright clips are
left exactly as they are."""
import subprocess

import numpy as np

DARK_Y = 65.0        # mean luma (0-255) below this is dark/muddy -> lifted
DEEP_Y = 20.0        # at or below this the lift is at its maximum


def dark_lift(mean_y):
    """Extra ffmpeg filter (starting with ',') for a clip of this mean luma, or '' when it is bright enough."""
    try:
        y = float(mean_y)
    except Exception:
        return ""
    if not (y == y) or y >= DARK_Y:
        return ""
    k = min(1.0, max(0.0, (DARK_Y - y) / (DARK_Y - DEEP_Y)))
    gamma = 1.15 + 0.20 * k            # 1.15 .. 1.35: lifts shadows/mids, white stays white
    bright = 0.03 + 0.05 * k           # 0.03 .. 0.08 black-level lift, tapered to 0 at white -> highlights never clip
    return f",eq=gamma={gamma:.3f}:contrast=1.040,curves=all='0/{bright:.3f} 1/1'"


def apply_lift(frame, mean_y=None):
    """numpy preview of dark_lift on an 8-bit luma/RGB frame (same maths as the ffmpeg eq + curves filters)."""
    f = np.asarray(frame, np.float32) / 255.0
    y = float(f.mean() * 255.0) if mean_y is None else float(mean_y)
    if not dark_lift(y):
        return np.asarray(frame)
    k = min(1.0, max(0.0, (DARK_Y - y) / (DARK_Y - DEEP_Y)))
    gamma, bright = 1.15 + 0.20 * k, 0.03 + 0.05 * k
    f = np.clip((f - 0.5) * 1.04 + 0.5, 0.0, 1.0) ** (1.0 / gamma)
    f = bright + (1.0 - bright) * f
    return np.clip(f * 255.0 + 0.5, 0, 255).astype(np.uint8)


def mean_luma(src, start, dur, vf_pre="", n=4, timeout=60):
    """Mean luma (0-255) of n frames spread over src[start, start+dur], after vf_pre (crop + grade). None on error."""
    vals = []
    for q in range(n):
        t = float(start) + float(dur) * (q + 0.5) / n
        vf = ",".join(x for x in (vf_pre.strip(","), "scale=256:-2", "format=gray") if x)
        try:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", src, "-frames:v", "1",
                                  "-vf", vf, "-f", "rawvideo", "-"], capture_output=True, timeout=timeout).stdout
        except Exception:
            continue
        if raw:
            vals.append(float(np.frombuffer(raw, np.uint8).mean()))
    return float(np.median(vals)) if vals else None
