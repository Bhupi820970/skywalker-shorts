"""Reference caption styles S01-S10 (BiBi approved the sample photos Dec 8 2026, t647u; replaces G01-G15).

From his 3 reference Shorts (John Wick gXzy2YIxSFc, Endgame 2YvRSVuGeIk, JJK B-EgX7c_2tg): one short phrase at a
time, the style changes from line to line, the words pop in instantly as they are spoken, the punch word in an
accent colour. BiBi's corrections (t645u): no glow / hazy background behind any caption, letters must be sharp
(no blur, no scanlines), caption low in the 16:9 picture so it never covers a character.
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FONT_DIR = ROOT / "remotion" / "public" / "fonts"
FONT_FILES = {
    "quantico": "Quantico-BoldItalic.ttf", "chakra": "ChakraPetch-BoldItalic.ttf",
    "poppinsi": "Poppins-SemiBoldItalic.ttf", "playfairi": "PlayfairDisplay-Italic-VF.ttf",
    "archivo": "ArchivoBlack-Regular.ttf",
}
# variable-font weight used for measuring; SkyCaptions.tsx draws with the same CSS weight (event word "wt")
VAR_FONTS = {"playfairi"}

WHITE, GOLD, CYAN, RED = (255, 255, 255), (255, 196, 40), (40, 230, 255), (255, 55, 45)
GREEN, CREAM, SERIF_GOLD = (90, 255, 120), (255, 240, 190), (255, 180, 50)

# BiBi approved these 10 on Dec 8 2026 (t647u, sample photos /caption-samples 01-10), replacing G01-G15:
# crisp letters with a thin dark outline + small drop shadow, NO glow / haze behind the words, NO scanlines,
# each word pops in instantly when it is spoken, placed low in the picture and never on a face.
# id: name, font, weight, case, base colour, key colour, glow(unused), italic, fx, reveal, size mul, layout
#   layout: "" one block | "key_first" key = first content word | "two_line" last words on a 2nd line in caps,
#   key colour and bigger | "climax" key word much bigger
_S = [
    ("S01", "Cyber gold", "quantico", 700, "upper", GOLD, GOLD, None, False, "", "word", 1.15, ""),
    ("S02", "Cyber cyan", "quantico", 700, "upper", CYAN, CYAN, None, False, "", "word", 1.05, ""),
    ("S03", "Keyword + white", "quantico", 700, "upper", WHITE, GOLD, None, False, "", "word", 1.0, "key_first"),
    ("S04", "Two line gold", "quantico", 700, "upper", CREAM, GOLD, None, False, "", "word", 0.9, "two_line"),
    ("S05", "Clean red key", "poppinsi", 600, "sentence", WHITE, RED, None, False, "", "word", 0.95, ""),
    ("S06", "Neon green", "chakra", 700, "sentence", GREEN, GREEN, None, False, "", "word", 1.0, ""),
    ("S07", "Climax red", "quantico", 700, "upper", WHITE, RED, None, False, "", "word", 1.0, "climax"),
    ("S08", "Serif gold words", "playfairi", 700, "sentence", WHITE, SERIF_GOLD, None, False, "", "word", 0.9, "two_line"),
    ("S09", "Serif red words", "playfairi", 700, "sentence", WHITE, RED, None, False, "", "word", 0.92, "two_line"),
    ("S10", "Anime bold white", "archivo", 400, "upper", WHITE, WHITE, None, False, "", "word", 1.0, ""),
]
STYLES = {s[0]: {"id": s[0], "name": s[1], "font": s[2], "wt": s[3], "case": s[4], "color": s[5], "key": s[6],
                 "glow": s[7], "italic": s[8], "fx": s[9], "reveal": s[10], "mul": s[11], "layout": s[12],
                 "font2": None}
          for s in _S}
IDS = [s[0] for s in _S]
assert len(IDS) == 10 and len({(s["font"], s["color"], s["key"], s["layout"]) for s in STYLES.values()}) == 10

FILLER = set("""a an the to of and or but so is are am was were be been i you he she it we they me him her us them my
your his its our their this that these those in on at for with as by from up out do does did not no yes yeah oh uh um
huh hey just got get gonna gotta will would can could should there here what who how why when where if then than all
some kind i'm it's that's don't you're i'll we're""".split())
WORDS_PER_PHRASE = 4          # one short phrase at a time (reference: 1-5 words)
BASE_PX = 42                  # key size on the 1080-wide frame (was 54; BiBi Dec 9: captions smaller)
MAX_LINE_FRAC = 0.84          # a line never wider than 84 % of the picture
FADE_IN_S, FADE_OUT_S = 0.0, 0.0   # instant pop, like the reference edits


def hexcol(c) -> str:
    return "#%02X%02X%02X" % tuple(c[:3])


def sequence(n: int, seed: str = "") -> list[str]:
    """Per-line style ids: all 10 used before any repeats, never the same style on two lines in a row."""
    order = sorted(IDS, key=lambda s: zlib.crc32(f"{seed}:{s}".encode()))
    out: list[str] = []
    rnd = 0
    while len(out) < n:
        cyc = order if rnd == 0 else sorted(IDS, key=lambda s: zlib.crc32(f"{seed}:{rnd}:{s}".encode()))
        if out and cyc[0] == out[-1]:
            cyc = cyc[1:] + cyc[:1]
        out += cyc
        rnd += 1
    return out[:n]


def _base(t: str) -> str:
    return re.sub(r"[^a-z']", "", t.lower())


def key_index(words: list[str], style: dict) -> int | None:
    """The punch word of the phrase: last non-filler word (G06: the first one, like 'STOLE that from me!')."""
    keys = [i for i, w in enumerate(words) if _base(w) and _base(w) not in FILLER and len(_base(w)) > 2]
    if not keys:
        keys = [i for i, w in enumerate(words) if _base(w)]
    if not keys:
        return None
    return keys[0] if style.get("layout") == "key_first" else keys[-1]


def apply_case(t: str, case: str, first: bool) -> str:
    if case == "upper":
        return t.upper()
    if case == "lower":
        return t.lower()
    low = t.lower()
    if low == "i" or low.startswith("i'"):
        return "I" + low[1:]
    return (low[:1].upper() + low[1:]) if first else low


_FC: dict = {}


def font(key: str, size: int, wt: int | None = None):
    from PIL import ImageFont
    k = (key, int(size), wt if key in VAR_FONTS else None)
    if k not in _FC:
        f = ImageFont.truetype(str(FONT_DIR / FONT_FILES[key]), max(8, int(size)))
        if key in VAR_FONTS and wt:
            try:
                axes = f.get_variation_axes()
                f.set_variation_by_axes([wt if i == 0 else a.get("default", 0) for i, a in enumerate(axes)])
            except Exception:
                pass
        _FC[k] = f
    return _FC[k]


def items_for(words: list[dict], style: dict, scale: float = 1.0) -> list[dict]:
    """words: [{word, s, e}] -> styled word items {t, c, g, f, wt, size, s, e, key, dim, italic}."""
    raw = [str(w.get("word") or "").strip() for w in words]
    ki = key_index(raw, style)
    n = len([r for r in raw if r])
    size = int(BASE_PX * style["mul"] * scale * ({1: 1.3, 2: 1.15, 3: 1.05}.get(n, 1.0)))
    out = []
    for i, (w, r) in enumerate(zip(words, raw)):
        if not r:
            continue
        is_key = i == ki
        f, wt, italic = style["font"], style["wt"], False
        out.append({"t": apply_case(r, style["case"], first=not out), "s": float(w["s"]), "e": float(w["e"]),
                    "c": hexcol(style["key"] if is_key else style["color"]),
                    "g": "",
                    "f": f, "wt": wt, "italic": bool(italic), "key": is_key,
                    "dim": False,
                    "size": int(size * (1.7 if is_key and style.get("layout") == "climax" else 1.0))})
    return out


def _wwidth(it: dict) -> float:
    f = font(it["f"], it["size"], it["wt"])
    return float(f.getlength(it["t"])) + (0.12 * it["size"] if it.get("italic") else 0.0)


def layout(items: list[dict], style: dict, max_w: float):
    """Lines of the phrase. Two-tone styles (G03) put the last word(s) on a 2nd line in the 2nd font, like
    'A FINAL GIFT FROM / MY WIFE.'; any line wider than max_w wraps. Returns (lines, w, h, pad)."""
    its = [dict(x) for x in items]
    if style.get("layout") == "two_line" and len(its) >= 2:
        # 'A FINAL GIFT FROM / MY WIFE.' and 'No, He wiped my / FACE WITH A PLANET': the punch words go on
        # line 2 in caps, in the key colour, a little bigger; line 1 stays in the base colour
        cut = max(1, len(its) - (3 if len(its) >= 6 else 2 if len(its) >= 3 else 1))
        for i, it in enumerate(its):
            if i >= cut:
                it.update(line2=True, t=it["t"].upper(), c=hexcol(style["key"]), key=True,
                          size=int(it["size"] * (1.25 if style["font"] == "quantico" else 1.08)))
            else:
                it.update(c=hexcol(style["color"]), key=False)
    lines, cur, cw = [], [], 0.0
    for it in its:
        ww = _wwidth(it)
        sp = it["size"] * 0.28
        if cur and (cw + sp + ww > max_w or (it.get("line2") and not cur[-1].get("line2"))):
            lines.append(cur)
            cur, cw = [], 0.0
        cur.append(it)
        cw += (sp if len(cur) > 1 else 0.0) + ww
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:
        ws = [_wwidth(it) for it in ln]
        sp = int(max(it["size"] for it in ln) * 0.28)
        h = max(int(it["size"] * 1.18) for it in ln)
        out.append({"words": ln, "w": int(sum(ws) + sp * (len(ln) - 1)), "h": h, "sp": sp})
    pad = 30
    bw = max(l["w"] for l in out) + 2 * pad
    bh = sum(l["h"] for l in out) + 8 * (len(out) - 1) + 2 * pad
    return out, int(bw), int(bh), pad


def centre_spots(lay: dict, bw: int, bh: int) -> list[tuple[int, int]]:
    """Centred x; low in the picture first so the caption never sits on a character, then higher."""
    px, py, pw, ph = int(lay["plate_x"]), int(lay["plate_y"]), int(lay["plate_w"]), int(lay["plate_h"])
    x = int(px + (pw - bw) / 2)
    m = int(0.03 * ph)
    out = []
    for fy in (0.82, 0.76, 0.88, 0.70, 0.64, 0.58, 0.30, 0.22, 0.16):   # low first: under the faces (BiBi t645u)
        y = int(py + ph * fy - bh / 2)
        y = min(max(y, py + m), py + ph - m - bh)
        if (x, y) not in out:
            out.append((x, y))
    return out
