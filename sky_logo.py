"""Skywalker transparent glass logo (BiBi t686u/t687u: Vice Cartel style, font pick 4 = Cinzel).

The letters are "frosted glass": the live video under each letter is blurred and lifted a
little, with a faint white edge and soft shadow, so the mark reads on any scene but stays
see-through. Applied once on the final 2160x3840 file after the upscale.

Our own mark is never a logo hit: logo_guard.scan_video greys LOGO_BOX before Gemini looks.
SKY_LOGO=0 turns it off.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parent
TEXT = "SKYWALKER"
FONT = REPO / "fonts" / "Cinzel-Bold.ttf"
HEIGHT = 0.027        # font size / frame height (Vice Cartel 0.034; BiBi: a bit smaller)
BOTTOM = 0.14         # old spot (box bottom above the frame bottom) - only used with SKY_LOGO_OLD_SPOT=1
# BiBi Dec 9 (t700u): the mark sits INSIDE the picture, a little above the plate's bottom edge, never on the
# blurred fill below it. Real position comes from layout.json (plate_y + plate_h).
PLATE_BOTTOM = 0.60    # plate bottom / frame height when layout.json is not at hand (old full-width 2.4-2.7:1 plate)
IN_PLATE = 0.018       # box bottom above the plate bottom (frame-height fraction, ~35 px at 1920)
PAD_FRAC = 0.0062     # padding / frame height (12 px at 1920)
BLUR_FRAC = 0.0052    # blur sigma / frame height (10 px at 1920)
LIFT = 1.14           # brightness of the glass (Vice Cartel 1.18; lower = more see-through)
TINT = 14             # white tint 0..255 (Vice Cartel 22)
GLASS = 0.48          # glass opacity (Vice Cartel 0.60; BiBi: more transparent)
EDGE = 0.32           # white edge opacity (Vice Cartel 0.38)
SHADOW = 0.08         # shadow opacity (Vice Cartel 0.12)
# Relative box (x0, y0, x1, y1) with margin around the default spot; logo_guard greys it (guard_box(layout)).
LOGO_BOX = (0.25, PLATE_BOTTOM - IN_PLATE - 0.055, 0.75, PLATE_BOTTOM - IN_PLATE + 0.012)


def plate_bottom(layout: dict | None) -> float:
    """Plate bottom edge as a frame fraction from pipeline layout.json (1080x1920 master coords)."""
    try:
        return (float(layout["plate_y"]) + float(layout["plate_h"])) / 1920.0
    except Exception:
        return PLATE_BOTTOM


def enabled() -> bool:
    return os.environ.get("SKY_LOGO", "1") != "0" and FONT.exists()


def box(W: int, H: int, pb: float | None = None):
    f = ImageFont.truetype(str(FONT), max(8, int(H * HEIGHT)))
    bb = f.getbbox(TEXT)
    pad = max(4, int(H * PAD_FRAC))
    bw, bh = bb[2] - bb[0] + 2 * pad, bb[3] - bb[1] + 2 * pad
    bw, bh = bw + bw % 2, bh + bh % 2
    x = ((W - bw) // 2) & ~1
    if os.environ.get("SKY_LOGO_OLD_SPOT") == "1":
        y = (H - bh - int(H * BOTTOM)) & ~1
    else:
        y = (int(H * (pb if pb is not None else PLATE_BOTTOM)) - bh - int(H * IN_PLATE)) & ~1
    y = max(0, min(y, H - bh))
    return x, y, bw, bh, f, bb, pad


def make_assets(W: int, H: int, work: Path, pb: float | None = None):
    """Glass alpha mask (gray) and edge+shadow overlay (RGBA), both box-sized."""
    x, y, bw, bh, f, bb, pad = box(W, H, pb)
    m = Image.new("L", (bw, bh), 0)
    ImageDraw.Draw(m).text((pad - bb[0], pad - bb[1]), TEXT, font=f, fill=255)
    glass = m.point(lambda v: int(v * GLASS))
    deco = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
    sh = m.filter(ImageFilter.GaussianBlur(max(2, H // 480))).point(lambda v: int(v * SHADOW))
    off = max(1, H // 640)
    sh = ImageChops.offset(sh, off, off + off // 2)
    deco.paste(Image.new("RGBA", (bw, bh), (0, 0, 0, 255)), (0, 0), sh)
    edge = ImageChops.subtract(m, m.filter(ImageFilter.MinFilter(3 if H < 2500 else 5))).point(lambda v: int(v * EDGE))
    deco.paste(Image.new("RGBA", (bw, bh), (255, 255, 255, 255)), (0, 0), edge)
    work.mkdir(parents=True, exist_ok=True)
    gp, dp = work / "sky_logo_glass.png", work / "sky_logo_deco.png"
    glass.save(gp)
    deco.save(dp)
    return (x, y, bw, bh), gp, dp


def filter_graph(W: int, H: int, x: int, y: int, bw: int, bh: int) -> str:
    sig = max(2.0, H * BLUR_FRAC)
    a = 1.0 - TINT / 255.0
    lut = f"clip(val*{LIFT * a:.4f}+{TINT},0,255)"
    return (f"[0:v]split[a][b];"
            f"[b]crop={bw}:{bh}:{x}:{y},gblur=sigma={sig:.1f},format=rgb24,"
            f"lutrgb=r='{lut}':g='{lut}':b='{lut}',format=rgba[g0];"
            f"[1:v]format=gray[m];[g0][m]alphamerge[g];"
            f"[a][g]overlay={x}:{y}:format=auto:shortest=1[v1];"
            f"[v1][2:v]overlay={x}:{y}:format=auto:shortest=1,format=yuv420p[v]")


def _dur(p: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _wh(p: Path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(p)], capture_output=True, text=True, check=True)
    w, h = r.stdout.strip().split(",")[:2]
    return int(w), int(h)


def apply(video: Path, work: Path | None = None, layout: dict | None = None) -> bool:
    """Burn the glass logo into `video` in place. Returns False (file untouched) on any error."""
    video = Path(video)
    if not enabled() or not video.exists():
        return False
    work = Path(work or video.parent) / "sky_logo"
    tmp = video.with_name(video.stem + ".logo.mp4")
    try:
        W, H = _wh(video)
        dur = _dur(video)
        (x, y, bw, bh), gp, dp = make_assets(W, H, work, plate_bottom(layout))
        crf = "18" if H >= 2160 else "17"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-loop", "1", "-i", str(gp),
                        "-loop", "1", "-i", str(dp), "-filter_complex", filter_graph(W, H, x, y, bw, bh),
                        "-map", "[v]", "-map", "0:a?", "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "medium",
                        "-crf", crf, "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(tmp)],
                       check=True, timeout=1800)
        if _wh(tmp) != (W, H) or abs(_dur(tmp) - dur) > 0.25:
            raise RuntimeError("size/duration changed")
        shutil.move(str(tmp), str(video))
        print(f"  glass logo {TEXT} burned at {x},{y} {bw}x{bh}", flush=True)
        return True
    except Exception as e:
        tmp.unlink(missing_ok=True)
        print(f"  glass logo skipped: {e}", flush=True)
        return False


def guard_box(layout: dict | None = None) -> dict:
    """logo_guard story_caption_boxes entry (1080x1920 coords) covering our mark for the whole video."""
    x0, y0, x1, y1 = LOGO_BOX
    d = plate_bottom(layout) - PLATE_BOTTOM
    y0, y1 = max(0.0, y0 + d), min(1.0, y1 + d)
    return {"t0": -1.0, "t1": 1e9, "box": [int(x0 * 1080), int(y0 * 1920), int((x1 - x0) * 1080),
                                          int((y1 - y0) * 1920)]}
