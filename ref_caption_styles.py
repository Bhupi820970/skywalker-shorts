"""Reference caption styles (BiBi Dec 8 2026, t633u: "alg alg type k style ... kase words aa rhe kase bolne pr").

Studied from his reference Short (youtube.com/shorts/gXzy2YIxSFc, John Wick) and his 13 screenshots (Vinland Saga,
John Wick edits). What the reference does, and what this module reproduces:
  - ONE short phrase at a time (1-5 words, at most 2 lines), centred around the middle of the picture, never on a face.
  - The words appear AS THEY ARE SPOKEN (word-by-word fade-in on the word's start time); digital / scanline looks
    type the letters in. The phrase fades out at its end. No box, no pill, no hard drop shadow behind the words.
  - The STYLE CHANGES FROM LINE TO LINE inside one video: gold digital glow, cyan glow italic, yellow two-tone with a
    different second-line font, white + red key word, white + cyan key word, yellow italic key word + white caps,
    cyan/green scanline caps, green glow rounded, yellow glow rounded, red glitch key word, white glowing caps,
    gold key word over faded white words, purple-glow lowercase, soft cyan subtitle, warm beige glow.
  - The key word (the punch of the line) gets an accent colour and its own glow.
Fonts are OFL files in remotion/public/fonts (Orbitron, Audiowide, Exo 2 italic, Rajdhani, Russo One are new).
No channel watermark, no end card, R00 (Playfair serif glow) is never used.
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FONT_DIR = ROOT / "remotion" / "public" / "fonts"
FONT_FILES = {
    "orbitron": "Orbitron-VF.ttf", "audiowide": "Audiowide-Regular.ttf", "exo2i": "Exo2-Italic-VF.ttf",
    "rajdhani": "Rajdhani-Bold.ttf", "russo": "RussoOne-Regular.ttf", "montserrat": "Montserrat-VF.ttf",
    "inter": "Inter-VF.ttf", "poppins": "Poppins-Black.ttf", "barlow": "BarlowCondensed-BlackItalic.ttf",
    "fredoka": "Fredoka-VF.ttf",
}
# variable-font weight used for measuring; SkyCaptions.tsx draws with the same CSS weight (event word "wt")
VAR_FONTS = {"orbitron", "exo2i", "montserrat", "inter", "fredoka"}

WHITE, GOLD, YELLOW, CYAN = (255, 255, 255), (250, 204, 21), (255, 226, 64), (34, 230, 255)
RED, GREEN, MINT, PURPLE = (239, 35, 60), (110, 255, 120), (110, 255, 210), (178, 92, 255)
ICE, BEIGE, AMBER = (175, 235, 255), (245, 225, 190), (255, 214, 90)

# id: name, font, weight, case, base colour, key colour, glow colour, italic, fx, reveal, size mul, line-2 font
#   fx: "" | "scan" (scanline letters) | "glitch" (RGB split on the key word) | "fade_rest" (non-key words faded)
#   reveal: "word" (each word fades in on its start) | "letters" (letters typed in while the word is said)
_S = [
    ("G01", "Gold digital glow", "orbitron", 800, "upper", GOLD, WHITE, GOLD, False, "", "letters", 1.0, None),
    ("G02", "Cyan glow italic", "exo2i", 800, "upper", CYAN, WHITE, CYAN, True, "", "letters", 1.05, None),
    ("G03", "Yellow two-tone glow", "russo", 400, "upper", YELLOW, WHITE, YELLOW, False, "", "word", 0.98, "audiowide"),
    ("G04", "White + red key word", "inter", 700, "sentence", WHITE, RED, WHITE, False, "", "word", 0.92, None),
    ("G05", "White + cyan key word", "montserrat", 700, "sentence", WHITE, CYAN, WHITE, False, "", "word", 0.92, None),
    ("G06", "Yellow italic key + white caps", "russo", 400, "upper", WHITE, YELLOW, YELLOW, False, "", "word", 1.0, "barlow"),
    ("G07", "Mint scanline caps", "orbitron", 900, "upper", MINT, CYAN, MINT, False, "scan", "letters", 0.95, None),
    ("G08", "Green glow rounded", "audiowide", 400, "sentence", GREEN, WHITE, GREEN, False, "", "word", 0.92, None),
    ("G09", "Amber glow rounded", "audiowide", 400, "sentence", AMBER, WHITE, AMBER, False, "", "word", 0.92, None),
    ("G10", "Red glitch key word", "russo", 400, "upper", WHITE, RED, RED, True, "glitch", "word", 1.05, None),
    ("G11", "White glowing caps", "montserrat", 800, "upper", WHITE, WHITE, WHITE, False, "", "word", 1.0, None),
    ("G12", "Gold key over faded white", "montserrat", 800, "upper", WHITE, GOLD, GOLD, False, "fade_rest", "word", 1.0, None),
    ("G13", "Purple glow lowercase", "fredoka", 600, "lower", WHITE, (225, 190, 255), PURPLE, False, "", "word", 1.0, None),
    ("G14", "Soft ice subtitle", "inter", 600, "sentence", ICE, WHITE, CYAN, False, "", "word", 0.86, None),
    ("G15", "Warm beige glow", "montserrat", 700, "lower", BEIGE, (255, 196, 120), AMBER, False, "", "word", 0.92, None),
]
STYLES = {s[0]: {"id": s[0], "name": s[1], "font": s[2], "wt": s[3], "case": s[4], "color": s[5], "key": s[6],
                 "glow": s[7], "italic": s[8], "fx": s[9], "reveal": s[10], "mul": s[11], "font2": s[12]}
          for s in _S}
IDS = [s[0] for s in _S]
assert len(IDS) == 15 and len({(s["font"], s["fx"], s["color"], s["key"]) for s in STYLES.values()}) == 15

FILLER = set("""a an the to of and or but so is are am was were be been i you he she it we they me him her us them my
your his its our their this that these those in on at for with as by from up out do does did not no yes yeah oh uh um
huh hey just got get gonna gotta will would can could should there here what who how why when where if then than all
some kind i'm it's that's don't you're i'll we're""".split())
WORDS_PER_PHRASE = 4          # one short phrase at a time (reference: 1-5 words)
BASE_PX = 64                  # key size on the 1080-wide frame (reference ~55-70 px)
MAX_LINE_FRAC = 0.84          # a line never wider than 84 % of the picture
FADE_IN_S, FADE_OUT_S = 0.12, 0.16


def hexcol(c) -> str:
    return "#%02X%02X%02X" % tuple(c[:3])


def sequence(n: int, seed: str = "") -> list[str]:
    """Per-line style ids: all 15 used before any repeats, never the same style on two lines in a row."""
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
    return keys[0] if style["id"] == "G06" else keys[-1]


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
        f, wt, italic = style["font"], style["wt"], style["italic"] and (is_key or style["fx"] != "glitch")
        if style["id"] == "G06" and is_key:          # yellow italic key word in another font
            f, wt, italic = style["font2"], 400, True
        out.append({"t": apply_case(r, style["case"], first=not out), "s": float(w["s"]), "e": float(w["e"]),
                    "c": hexcol(style["key"] if is_key else style["color"]),
                    "g": hexcol(style["glow"] if not (is_key and style["id"] in ("G04", "G05")) else style["key"]),
                    "f": f, "wt": wt, "italic": bool(italic), "key": is_key,
                    "dim": bool(style["fx"] == "fade_rest" and not is_key),
                    "size": int(size * (1.12 if is_key and style["id"] in ("G10", "G12") else 1.0))})
    return out


def _wwidth(it: dict) -> float:
    f = font(it["f"], it["size"], it["wt"])
    return float(f.getlength(it["t"])) + (0.12 * it["size"] if it.get("italic") else 0.0)


def layout(items: list[dict], style: dict, max_w: float):
    """Lines of the phrase. Two-tone styles (G03) put the last word(s) on a 2nd line in the 2nd font, like
    'A FINAL GIFT FROM / MY WIFE.'; any line wider than max_w wraps. Returns (lines, w, h, pad)."""
    its = [dict(x) for x in items]
    if style.get("font2") and style["id"] == "G03" and len(its) >= 3:
        cut = max(1, len(its) - (2 if len(its) >= 4 else 1))
        for it in its[cut:]:
            it.update(f=style["font2"], wt=400, line2=True, c=hexcol(style["key"]) if it["key"] else it["c"])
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
    """Centred x; y around the middle of the picture first (reference), then a little higher / lower."""
    px, py, pw, ph = int(lay["plate_x"]), int(lay["plate_y"]), int(lay["plate_w"]), int(lay["plate_h"])
    x = int(px + (pw - bw) / 2)
    m = int(0.03 * ph)
    out = []
    for fy in (0.52, 0.44, 0.60, 0.36, 0.68, 0.28, 0.76, 0.20, 0.84):
        y = int(py + ph * fy - bh / 2)
        y = min(max(y, py + m), py + ph - m - bh)
        if (x, y) not in out:
            out.append((x, y))
    return out
