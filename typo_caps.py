"""Riyio typography captions on Skywalker Shorts (BiBi Dec 4: "skywalker video riyio ki trh").

One caption system for the dialogue act (dialogue_caps) and the music-only story beats (story_captions):
  1. caption_rotation picks ONE of riyio's 15 typography styles for the video (never R00 / Playfair glow,
     no repeat until all 15 were used) and measures every word with the exact Remotion font files.
  2. Each line is placed BESIDE the speaker with the existing Skywalker placement (dialogue_caps.place):
     never on a face, inside the picture, the white hook bar untouched, stable inside a shot.
  3. remotion/src/SkyCaptions.tsx (riyio's own Caption / lookStyle code) draws the events on a transparent
     1080x1920 overlay, which is laid over the finished Short in one pass (no blur box, no crop, no scale).
     If Remotion is not available the same events are burned as ASS in the SAME style font (never Playfair).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import caption_rotation as CR

ROOT = Path(__file__).resolve().parent
REMOTION = ROOT / "remotion"
W, H, FPS = 1080, 1920, 30
EVENTS_NAME = "caption_events.json"


def chunk(words: list[dict], per: int) -> list[list[dict]]:
    """Split a spoken group into the style's word count (riyio pattern 'words')."""
    per = max(1, int(per or 3))
    return [words[i:i + per] for i in range(0, len(words), per)] if words else []


def _overlap(a, b) -> int:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return max(0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0, min(ay + ah, by + bh) - max(ay, by))


def make_events(groups: list[dict], pat: dict, lay: dict, faces_at=None, shots=None, place=None,
                punch_last: bool = True) -> list[dict]:
    """groups: [{start, end, words: [{word, s, e}]}] on the output timeline -> SkyCaptions events.
    place(bw, bh, lay, faces, locked) -> ((x, y, w, h), zone) is Skywalker's speaker-side placement."""
    if place is None:
        import dialogue_caps
        place = dialogue_caps.place
    if pat.get("per_line"):
        return make_ref_events(groups, pat, lay, faces_at, shots, place=place)
    size_h = W * CR.BASE_FRAC
    all_w = [w for g in groups for w in g["words"]]
    for i, w in enumerate(all_w):
        w["i"] = i
    keys = [w for w in all_w if CR.clean_word(w["word"])
            and __import__("re").sub(r"[^a-z']", "", CR.clean_word(w["word"]).lower()) not in CR.FILLER]
    punch_i = (keys[-1]["i"] if keys else (all_w[-1]["i"] if all_w else None)) if punch_last else None
    events, color_i, locked = [], 0, {}
    pw = int(lay["plate_w"])
    for g in groups:
        t0, t1 = float(g["start"]), float(g["end"])
        if t1 - t0 < 0.12:
            continue
        sk = None
        if shots:
            mid = (t0 + t1) / 2
            for k, (a, b) in enumerate(shots):
                if a <= mid < b:
                    sk = k
                    break
        faces = []
        if sk is not None and sk in locked:
            faces = locked[sk]["faces"]
        elif faces_at:
            try:
                faces = [tuple(int(v) for v in f) for f in (faces_at((t0 + t1) / 2) or [])]
            except Exception:
                faces = []
        nwords = len([w for w in g["words"] if CR.clean_word(w["word"])])
        k = CR.WORDS_SCALE.get(nwords, 0.92)
        ci0 = color_i
        items = []
        while True:   # riyio proportions; shrink to the readable minimum until it fits beside the speaker
            items, color_i = CR.style_items(g["words"], pat, size_h * k, ci0, punch_i)
            if not items:
                break
            lines, bw, bh, pad = CR.layout_block(items, pat["font"], pat["look"], pat.get("ls", 0.0))
            bw, bh = int(round(bw)), int(round(bh))
            (x, y, _, _), zone = place(bw, bh, lay, faces, locked.get(sk) if sk is not None else None)
            ok = bw <= pw * 0.92 and all(_overlap((x, y, bw, bh), tuple(f)) == 0 for f in faces)
            if ok or k < 0.6:
                break
            k *= 0.9
        if not items:
            continue
        if sk is not None and sk not in locked:
            locked[sk] = {"zone": zone, "cy": y + bh / 2, "cx": x + bw / 2, "faces": faces}
        align = "left" if zone == "right" else "right" if zone == "left" else "center"
        events.append({"start": round(t0, 3), "end": round(t1, 3), "x": int(x), "y": int(y), "w": bw, "h": bh,
                       "pad": pad, "align": align, "zone": zone,
                       "punch": any(it.get("punch") for it in items), "ls": pat.get("ls", 0.0),
                       "faces": [list(f) for f in faces],
                       "lines": [{"h": int(l["h"]), "sp": int(l["sp"]),
                                  "words": [{"t": it["t"], "c": it["c"], "size": int(it["size"]),
                                             "s": round(float(it["s"]), 3), "e": round(float(it["e"]), 3),
                                             "small": bool(it.get("small"))} for it in l["words"]]}
                                 for l in lines]})
    return events


def _faces_for(t0: float, t1: float, faces_at, shots, locked: dict):
    sk = None
    if shots:
        mid = (t0 + t1) / 2
        for k, (a, b) in enumerate(shots):
            if a <= mid < b:
                sk = k
                break
    if sk is not None and sk in locked:
        return sk, locked[sk]
    faces = []
    if faces_at:
        try:
            faces = [tuple(int(v) for v in f) for f in (faces_at((t0 + t1) / 2) or [])]
        except Exception:
            faces = []
    if sk is not None:
        locked[sk] = faces
    return sk, faces


def _face_pad(f) -> tuple:
    """Face box grown by 12 % (hair / chin): captions never touch a face."""
    x, y, w, h = f
    return (int(x - 0.12 * w), int(y - 0.12 * h), int(w * 1.24), int(h * 1.24))


def make_ref_events(groups: list[dict], pat: dict, lay: dict, faces_at=None, shots=None, place=None) -> list[dict]:
    """Reference captions (ref_caption_styles): one short phrase at a time, the STYLE CHANGES EVERY LINE (all 15
    before a repeat, never twice in a row), centred around the middle of the picture, never on a face (moved up /
    down, then shrunk, then beside the speaker; a phrase with no face-free spot is skipped), words fade in as they
    are spoken (letters typed in for the digital looks), key word in its accent colour + glow."""
    import ref_caption_styles as RS
    seq = RS.sequence(len(groups), str(pat.get("seed") or ""))
    pw = int(lay["plate_w"])
    events, locked, spot_lock = [], {}, {}
    for gi, g in enumerate(groups):
        t0, t1 = float(g["start"]), float(g["end"])
        if t1 - t0 < 0.12:
            continue
        st = RS.STYLES[seq[gi]]
        _sk, faces = _faces_for(t0, t1, faces_at, shots, locked)
        grown = [_face_pad(f) for f in faces]
        got = None
        lock_cy = spot_lock.get(_sk)
        # inside one shot the caption keeps its height (stable, like the reference): first try the locked spot
        # (shrinking if needed), only then move to another face-free spot
        for only_locked in ((True, False) if lock_cy is not None else (False,)):
            for k in (1.0, 0.9, 0.8, 0.72):
                items = RS.items_for(g["words"], st, k)
                if not items:
                    break
                lines, bw, bh, pad = RS.layout(items, st, pw * RS.MAX_LINE_FRAC - 60)
                spots = RS.centre_spots(lay, bw, bh)
                if only_locked:
                    spots = [min(spots, key=lambda q: abs(q[1] + bh / 2 - lock_cy))]
                for x, y in spots:
                    if all(_overlap((x, y, bw, bh), f) == 0 for f in grown):
                        got = (x, y, bw, bh, lines, pad, "centre")
                        break
                if got:
                    break
            if got:
                break
        if got is None and items and place is not None:
            (x, y, _, _), zone = place(bw, bh, lay, faces, None)
            if all(_overlap((x, y, bw, bh), f) == 0 for f in grown):
                got = (x, y, bw, bh, lines, pad, zone)
        if got is None:
            continue           # never a caption on a face
        x, y, bw, bh, lines, pad, zone = got
        if zone == "centre":
            spot_lock.setdefault(_sk, y + bh / 2)
        events.append({"start": round(t0, 3), "end": round(t1, 3), "x": int(x), "y": int(y), "w": int(bw),
                       "h": int(bh), "pad": pad, "align": "center", "zone": zone, "punch": False, "ls": 0.0,
                       "look": "ref", "style": st["id"], "fx": st["fx"], "reveal": st["reveal"],
                       "faces": [list(f) for f in faces],
                       "lines": [{"h": int(l["h"]), "sp": int(l["sp"]),
                                  "words": [{"t": it["t"], "c": it["c"], "g": it["g"], "f": it["f"], "wt": int(it["wt"]),
                                             "italic": bool(it["italic"]), "key": bool(it["key"]), "dim": bool(it["dim"]),
                                             "size": int(it["size"]), "s": round(float(it["s"]), 3),
                                             "e": round(float(it["e"]), 3), "small": False} for it in l["words"]]}
                                 for l in lines]})
    return events


def boxes(events: list[dict], pat: dict) -> list[dict]:
    return [{"t0": e["start"], "t1": e["end"], "box": [e["x"], e["y"], e["w"], e["h"]], "zone": e["zone"],
             "text": " ".join(w["t"] for l in e["lines"] for w in l["words"]), "faces": e.get("faces") or [],
             "style": e.get("style") or pat["id"]} for e in events]


def save(events: list[dict], pat: dict, work: Path) -> Path:
    p = Path(work) / EVENTS_NAME
    p.write_text(json.dumps({"style": pat["id"], "name": pat.get("name"), "font": pat["font"], "look": pat["look"],
                             "captions": events}, indent=1))
    return p


# ---------------------------------------------------------------- ASS fallback (same style font, never Playfair)
def _family(font_key: str) -> str:
    from PIL import ImageFont
    try:
        return ImageFont.truetype(str(CR.FONTS[font_key]), 40).getname()[0]
    except Exception:
        return "Anton"


def _ts(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600):d}:{int((t % 3600) // 60):02d}:{t % 60:05.2f}"


def _ass_col(hexcol: str) -> str:
    h = hexcol.lstrip("#")
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}&"


def _ref_family(key: str) -> str:
    from PIL import ImageFont
    import ref_caption_styles as RS
    try:
        return ImageFont.truetype(str(RS.FONT_DIR / RS.FONT_FILES[key]), 40).getname()[0]
    except Exception:
        return "Montserrat"


def _ref_ass_text(e: dict) -> str:
    """Same reference look as ASS: per-word font + colour + soft glow (blurred border in the glow colour), each
    word fading in on its spoken start, the phrase fading out."""
    parts = []
    for li, l in enumerate(e["lines"]):
        ws = []
        for w in l["words"]:
            ms = max(0, int(round((float(w["s"]) - 0.05 - float(e["start"])) * 1000)))
            alpha = "&H70&" if w.get("dim") else "&H00&"
            ws.append(r"{\fn%s\fs%d\1c%s\3c%s\bord3\blur6\shad0%s\alpha&HFF&\t(%d,%d,\alpha%s)}%s"
                      % (_ref_family(w.get("f") or "montserrat"), int(w["size"]), _ass_col(w["c"]),
                         _ass_col(w.get("g") or w["c"]), r"\i1" if w.get("italic") else r"\i0", ms, ms + 120,
                         alpha, w["t"]))
        parts.append(" ".join(ws))
    return r"\N".join(parts)


def write_ass(events: list[dict], pat: dict, path: Path) -> Path:
    fam = _family(pat["font"]) if pat.get("font") in CR.FONTS else "Montserrat"
    hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Typo,{fam},60,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,4,3,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for e in events:
        if e.get("look") == "ref":
            dur_ms = int(round((float(e["end"]) - float(e["start"])) * 1000))
            pos = r"\an5\pos(%d,%d)\fad(0,%d)" % (e["x"] + e["w"] // 2, e["y"] + e["h"] // 2, min(160, dur_ms // 3))
            rows.append(f"Dialogue: 0,{_ts(e['start'])},{_ts(e['end'])},Typo,,0,0,0,,{{{pos}}}{_ref_ass_text(e)}")
            continue
        txt = r"\N".join(" ".join("{\\fs%d\\1c%s}%s" % (w["size"], _ass_col(w["c"]), w["t"]) for w in l["words"])
                         for l in e["lines"])
        pos = r"\an5\pos(%d,%d)\fscx80\fscy80\t(0,160,\fscx100\fscy100)" % (e["x"] + e["w"] // 2, e["y"] + e["h"] // 2)
        rows.append(f"Dialogue: 0,{_ts(e['start'])},{_ts(e['end'])},Typo,,0,0,0,,{{{pos}}}{txt}")
    Path(path).write_text(hdr + "\n".join(rows) + "\n", encoding="utf-8")
    return Path(path)


# ---------------------------------------------------------------- Remotion overlay + burn
def remotion_ready() -> bool:
    return (REMOTION / "node_modules" / ".bin" / "remotion").exists()


def render_overlay(events: list[dict], pat: dict, dur: float, work: Path, timeout: int = 1500) -> Path | None:
    """Transparent ProRes 4444 overlay of the captions (riyio's Caption code). None on any failure."""
    if not events or not remotion_ready():
        return None
    work = Path(work)
    props = work / "caption_props.json"
    out = work / "caption_overlay.mov"
    props.write_text(json.dumps({"captions": events, "captionFont": pat["font"], "captionLook": pat["look"],
                                 "durationInFrames": max(1, int(round(float(dur) * FPS)))}))
    cmd = [str(REMOTION / "node_modules" / ".bin" / "remotion"), "render", "src/index.ts", "SkyCaptions",
           str(out.resolve()), f"--props={props.resolve()}", "--codec=prores", "--prores-profile=4444",
           "--pixel-format=yuva444p10le", "--image-format=png", "--log=error"]
    conc = os.environ.get("SKY_REMOTION_CONCURRENCY")
    if conc:
        cmd.append(f"--concurrency={conc}")
    try:
        subprocess.run(cmd, cwd=REMOTION, check=True, timeout=timeout)
        return out if out.exists() and out.stat().st_size > 0 else None
    except Exception as e:
        print(f"  typography overlay render failed ({type(e).__name__}: {str(e)[:160]}); ASS fallback", flush=True)
        return None


def burn(video: Path, events: list[dict], pat: dict, dur: float, work: Path) -> tuple[Path, str]:
    """Lay the captions over the finished 1080x1920 Short (audio copied). Returns (new file, how)."""
    work = Path(work)
    dst = work / "with_captions.mp4"
    ov = render_overlay(events, pat, dur, work)
    enc = ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "copy",
           "-movflags", "+faststart"]
    try:
        if ov:
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-i", str(ov), "-filter_complex",
                            "[0:v][1:v]overlay=0:0:format=auto:eof_action=pass[v]", "-map", "[v]", "-map", "0:a?",
                            *enc, str(dst)], check=True, timeout=1800)
            how = "remotion"
        else:
            ass = write_ass(events, pat, work / "typo_caps.ass")
            a = ass.as_posix().replace(":", r"\:")
            fd = CR.FONT_DIR.as_posix().replace(":", r"\:")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vf", f"ass={a}:fontsdir={fd}",
                            "-map", "0:v", "-map", "0:a?", *enc, str(dst)], check=True, timeout=1800)
            how = "ass"
        shutil.move(str(dst), str(video))
        return Path(video), how
    except Exception as e:
        print(f"  typography captions burn failed ({type(e).__name__}: {str(e)[:160]})", flush=True)
        return Path(video), "failed"
