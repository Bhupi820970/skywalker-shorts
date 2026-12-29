"""Auto light for dark / muddy scenes (BiBi Dec 20): measure the graded picture's mean luma and lift only the
clips that are really dark, smoothly and with a cap, so night/indoor scenes stay readable and bright clips are
left exactly as they are.

Dec 24: the lift no longer raises the black level. The old lift used eq gamma (which lifts black to grey in
ffmpeg) plus a black-level lift curves=all='0/{bright} 1/1'; together they put a grey/whitish haze over dark
shots (blacks sat around 24-31 instead of near 0). The same shadow/mid lift is now done with a curves filter
whose toe is pinned at 0/0, so blacks stay deep while shadows, midtones and faces get the same lift as before."""
import subprocess

import numpy as np

DARK_Y = 65.0        # mean luma (0-255) below this is dark/muddy -> lifted
DEEP_Y = 20.0        # at or below this the lift is at its maximum
TOE = 0.07           # below this input level the lift is eased back to 0 so pure black stays black
TOE_P = 0.6
LIFT_SAT = 1.06      # tiny saturation gain so lifted shadows do not look washed out
_XS = (0.0, 0.03, 0.08, 0.16, 0.28, 0.42, 0.58, 0.74, 0.88, 1.0)


def _strength(mean_y):
    try:
        y = float(mean_y)
    except Exception:
        return None
    if not (y == y) or y >= DARK_Y:
        return None
    return min(1.0, max(0.0, (DARK_Y - y) / (DARK_Y - DEEP_Y)))


def lift_points(k):
    """Curve points [(x, y), ...] (0..1) for lift strength k in 0..1."""
    gamma = 1.15 + 0.20 * k            # same shadow/mid lift as before
    bright = 0.03 + 0.05 * k           # old black-level lift amount, now faded to 0 at black
    pts = []
    for x in _XS:
        v = min(1.0, max(0.0, (x - 0.5) * 1.04 + 0.5)) ** (1.0 / gamma)
        v = bright + (1.0 - bright) * v
        w = min(1.0, x / TOE) ** TOE_P
        y = x + (v - x) * w
        if pts and y <= pts[-1][1]:
            y = pts[-1][1] + 0.002
        pts.append((x, min(1.0, y)))
    return pts


def dark_lift(mean_y):
    """Extra ffmpeg filter (starting with ',') for a clip of this mean luma, or '' when it is bright enough."""
    k = _strength(mean_y)
    if k is None:
        return ""
    pts = " ".join(f"{x:.3f}/{y:.3f}" for x, y in lift_points(k))
    return f",curves=all='{pts}',eq=saturation={LIFT_SAT:.2f}"


def apply_lift(frame, mean_y=None):
    """numpy preview of dark_lift on an 8-bit luma/RGB frame (same maths as the ffmpeg curves filter)."""
    f = np.asarray(frame, np.float32) / 255.0
    y = float(f.mean() * 255.0) if mean_y is None else float(mean_y)
    k = _strength(y)
    if k is None:
        return np.asarray(frame)
    pts = lift_points(k)
    xp = [p[0] for p in pts]; yp = [p[1] for p in pts]
    out = np.interp(f, xp, yp)
    if out.ndim == 3 and out.shape[-1] >= 3:          # eq saturation around the pixel luma
        l = (0.299 * out[..., 0] + 0.587 * out[..., 1] + 0.114 * out[..., 2])[..., None]
        out = l + (out - l) * LIFT_SAT
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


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
