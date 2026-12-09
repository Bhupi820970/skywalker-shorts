"""Riyio's 15 REAL typography caption styles for Skywalker (copied from riyio-edits 0d8ba75 pipeline_lib/captions.py).

Same 15 ids P01-P15 (caption_patterns.py placement rhythm/palette + TYPO font and letter treatment), same OFL font
files (remotion/public/fonts), same sizes, case rules, line flow and block padding. The words are measured here with
PIL using the exact font files Remotion loads, then remotion/src/SkyCaptions.tsx (riyio's Caption / lookStyle code,
copied as-is) draws them on a transparent overlay.
R00 (Playfair serif glow) is retired for good (BiBi Dec 4): it is not defined here, can never be picked (rotation,
mood lists, old history, CAPTION_STYLE force) and Playfair is not shipped with the caption fonts.
Rotation: every video gets a style not used since the last full cycle of all 15 (rebuilt from results/*.json "typo_style", see state_from_results).
"""
from __future__ import annotations
import os, re, zlib
from pathlib import Path

import caption_patterns as CP

ROOT = Path(__file__).resolve().parent
FONT_DIR = ROOT / "remotion" / "public" / "fonts"
FONTS = {"anton": FONT_DIR / "Anton-Regular.ttf",
         "archivo": FONT_DIR / "ArchivoBlack-Regular.ttf", "bebas": FONT_DIR / "BebasNeue-Regular.ttf",
         "fredoka": FONT_DIR / "Fredoka-VF.ttf", "caveat": FONT_DIR / "CaveatBrush-Regular.ttf",
         "courier": FONT_DIR / "CourierPrime-Bold.ttf", "montserrat": FONT_DIR / "Montserrat-VF.ttf",
         "poppins": FONT_DIR / "Poppins-Black.ttf", "barlow": FONT_DIR / "BarlowCondensed-BlackItalic.ttf",
         "raleway": FONT_DIR / "Raleway-VF.ttf", "oswald": FONT_DIR / "Oswald-VF.ttf", "rubik": FONT_DIR / "Rubik-VF.ttf",
         "rubikdirt": FONT_DIR / "RubikDirt-Regular.ttf", "bangers": FONT_DIR / "Bangers-Regular.ttf",
         "tiltneon": FONT_DIR / "TiltNeon-VF.ttf", "inter": FONT_DIR / "Inter-VF.ttf"}
# variable-font axes used for measuring (must match the CSS fontWeight in remotion/src/SkyCaptions.tsx)
FONT_AXES = {"fredoka": [700, 100], "montserrat": [800], "raleway": [300], "oswald": [700],
             "rubik": [800], "inter": [32, 600], "tiltneon": [0, 0]}

FILLER = set("""a an the to of and or but so is are am was were be been i you he she it we they
me him her us them my your his its our their this that these those in on at for with as by
from up out do does did not no yes yeah oh uh um huh hey just got get gonna gotta will would
can could should there here what who how why when where if then than all some kind""".split())

RED, ORANGE, PINK, GREEN, BLUE, YELLOW = (244, 63, 94), (251, 146, 60), (244, 114, 182), (52, 211, 153), (56, 189, 248), (250, 204, 21)
# 15 REAL typography styles (BiBi Dec 4 14:4x t612u/t614u/t617u: "colour badl rha hai style nhi"). The old P01-P15
# were all Anton + shadow with only colour/size/place changed. Now every id has its own OFL font AND its own letter
# treatment, rendered by Remotion (JuraijEdit.tsx lookStyle). Position / word count / palette still come from the
# pro-edit pattern; the placement engine (beside the speaker, never on a face) is unchanged.
#   case: how the words are written; ls: letter spacing (em); fmul/kmul: filler/key size multipliers.
TYPO = {
    "P01": {"keys": [(250, 204, 21)], "name": "Heavy outline", "font": "archivo", "look": "outline", "case": "upper", "ls": 0.0},
    "P02": {"keys": [(255, 255, 255), (232, 196, 104)], "name": "Tall condensed", "font": "bebas", "look": "condensed", "case": "upper", "ls": 0.06, "kmul": 1.2, "fmul": 1.15},
    "P03": {"keys": [(236, 72, 153)], "name": "Rounded bubble", "font": "fredoka", "look": "rounded", "case": "lower", "ls": 0.0},
    "P04": {"keys": [(250, 204, 21)], "name": "Handwritten brush", "font": "caveat", "look": "hand", "case": "title", "ls": 0.0, "kmul": 1.15, "fmul": 1.15},
    "P05": {"keys": [(245, 236, 215)], "name": "Typewriter", "font": "courier", "look": "typewriter", "case": "lower", "ls": 0.0, "kmul": 0.8, "fmul": 0.95},
    "P06": {"keys": [(239, 68, 68)], "name": "Word pills", "font": "montserrat", "look": "pill", "case": "upper", "ls": 0.0, "kmul": 0.78, "fmul": 0.95},
    "P07": {"keys": [(52, 211, 153)], "name": "Karaoke", "font": "poppins", "look": "karaoke", "case": "upper", "ls": 0.0, "kmul": 0.85},
    "P08": {"keys": [(255, 255, 255)], "name": "Italic dramatic", "font": "barlow", "look": "italic", "case": "upper", "ls": 0.02, "kmul": 1.1},
    "P09": {"keys": [(147, 197, 253)], "name": "Thin modern", "font": "raleway", "look": "thin", "case": "lower", "ls": 0.16, "kmul": 0.8, "fmul": 0.95},
    "P10": {"keys": [(244, 63, 94)], "name": "Stacked punch", "font": "oswald", "look": "stack", "case": "upper", "ls": 0.0, "kmul": 1.35, "fmul": 0.75},
    "P11": {"keys": [(250, 204, 21)], "name": "Highlighter", "font": "rubik", "look": "marker", "case": "title", "ls": 0.0, "kmul": 0.85},
    "P12": {"keys": [(239, 68, 68)], "name": "Rough stamp", "font": "rubikdirt", "look": "stamp", "case": "upper", "ls": 0.04, "kmul": 0.85},
    "P13": {"keys": [(220, 38, 38)], "name": "Comic", "font": "bangers", "look": "comic", "case": "upper", "ls": 0.04, "kmul": 1.1},
    "P14": {"keys": [(34, 211, 238)], "name": "Neon tube", "font": "tiltneon", "look": "neon", "case": "lower", "ls": 0.02, "kmul": 0.95},
    "P15": {"keys": [(250, 204, 21)], "name": "Subtitle bar", "font": "inter", "look": "bar", "case": "sentence", "ls": 0.0, "kmul": 0.62, "fmul": 0.85},
}
LOOKS = sorted({t["look"] for t in TYPO.values()})
# looks that flow the words into short even lines (n words per line) instead of one key word per line
FLOW_WORDS = {"bar": 3, "pill": 2, "karaoke": 2, "typewriter": 2, "thin": 2, "comic": 2}
FLOW_MAX_W = 400              # px on the 1080 frame: flowed lines stay narrow enough to sit beside the speaker
# extra room each treatment draws outside the letters (per word, as a share of the font size) / around the block
WORD_EXTRA = {"pill": 0.56, "marker": 0.2, "outline": 0.18, "comic": 0.12, "italic": 0.2, "karaoke": 0.16}
BLOCK_PAD = {"pill": 24, "bar": 30, "stamp": 30, "neon": 44, "hand": 30, "comic": 40, "italic": 30}

STYLES: dict = {}             # R00 (Playfair glow) is not defined in Skywalker at all; BANNED_STYLES guards old history
for _p in CP.PATTERNS:
    STYLES[_p["id"]] = {**_p, **TYPO[_p["id"]]}

# fitting styles per Gemini mood; the run rotates inside the list (all 15 styles P01-P15 are used, never R00)
BY_MOOD = {
    "dark_hype": ["P14", "P01", "P07"],
    "cold_sigma": ["P01", "P09", "P02"],
    "epic_cinematic": ["P04", "P07", "P02"],
    "emotional_romance": ["P09", "P04", "P14"],
    "hype": ["P05", "P02", "P01"],
}


# Caption style rotation (BiBi Dec 4 14:08: "captions k 12 style h na vo rept na hone chaye har video m alg").
# The real list is 16 styles, not 12: the 15 pro-edit patterns P01-P15 (caption_patterns.py, the same file in
# pro-edit / skywalker-shorts / riyio) + riyio's R00 reference glow. Every video gets a style that has not been used
# since the last full cycle; only after ALL 16 were used does the cycle start again (and never the same style twice
# in a row across the cycle boundary). The mood's preferred styles are tried first among the unused ones, so a mood
# never forces a repeat. History: results/*.json typo_style (state_from_results); the json file is only a local fallback.
# CAPTION_STYLE=<id> still forces one style (debug only).
# BiBi Dec 4 14:3x (t611u): "Isko hata ye na aana chaye" -> R00 (serif glow) must NEVER be picked again. Its definition
# stays only so old plans still load; nothing can select it (rotation, mood lists, old history, CAPTION_STYLE force).
# BiBi Dec 4 16:05 (t95u): word pills (red box) and the white comic bubble "chutiya lagta hai" -> never again.
# Highlighter + subtitle bar also paint a box behind the words (Skywalker rule: nothing behind captions) -> out too.
# BiBi Dec 6 11:21 (t161u, screenshots): pink rounded bubble (P03) and red stamp box (P12) out; every shadow/box
# style out (P08 italic double drop shadow); the tiny white words + giant key word caption (P10 stack) out.
BANNED_STYLES = frozenset({"R00", "P06", "P13", "P11", "P15", "P03", "P08", "P10", "P12"})
ROTATION = [p["id"] for p in CP.PATTERNS if p["id"] not in BANNED_STYLES]     # 7 styles: P01 P02 P04 P05 P07 P09 P14
USED_STYLES = Path(__file__).resolve().parent / "config" / "used_caption_styles.json"
USED_STYLES_KEEP = 200


def load_style_state(path: Path = USED_STYLES) -> dict:
    """{"cycle": [styles used in the running cycle, oldest first], "history": [every style used, capped]}."""
    import json
    try:
        d = json.loads(Path(path).read_text())
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    cyc = [x for x in d.get("cycle") or [] if isinstance(x, str) and x in ROTATION]
    hist = [x for x in d.get("history") or [] if isinstance(x, str) and x in ROTATION]
    return {"cycle": list(dict.fromkeys(cyc)), "history": hist}


def next_style_id(mood: str, state: dict, seed: str = "", rotation: list[str] | None = None) -> str:
    """A style not used in the running cycle (mood-preferred first). A full cycle starts again, never with the
    style used last."""
    rot = [s for s in (rotation or ROTATION) if s not in BANNED_STYLES]
    cyc = [x for x in state.get("cycle") or [] if x in rot]
    hist = [x for x in state.get("history") or [] if x in rot]
    unused = [s for s in rot if s not in cyc]
    if not unused:
        unused = [s for s in rot if not hist or s != hist[-1]]
    pref = [s for s in BY_MOOD.get(mood or "", []) if s in unused]
    if pref:
        return pref[0]
    return unused[zlib.crc32(seed.encode()) % len(unused)]


def advance(state: dict, sid: str, rotation: list[str] | None = None) -> dict:
    rot = rotation or ROTATION
    cyc = [x for x in state.get("cycle") or [] if x in rot]
    if sid in cyc or len(cyc) >= len(rot):
        cyc = []                                   # the cycle is complete: this style opens the next one
    return {"cycle": cyc + [sid], "history": ((state.get("history") or []) + [sid])[-USED_STYLES_KEEP:]}


# BiBi Dec 8 2026 (t633u + his John Wick / Vinland Saga reference): MANY styles inside ONE video, the style changes
# from line to line (ref_caption_styles G01-G15: glow, digital, scanline, italic, two-tone, keyword accent colours),
# centred around the middle of the picture, words appearing as they are spoken. This is the default for every
# video; the old one-style-per-video P rotation stays only for CAPTION_STYLE=<Pxx> debugging.
STYLES["REF"] = {"id": "REF", "name": "Reference mix: 15 styles, changing every line", "font": "montserrat",
                 "look": "ref", "words": 4, "per_line": True, "ls": 0.0, "case": "sentence", "keys": [(255, 255, 255)],
                 "filler": 0.052, "key": 0.098, "key_long": 0.082}
FONTS.setdefault("montserrat", FONT_DIR / "Montserrat-VF.ttf")
# every style a video may carry: one P style (forced / legacy) or REF, the reference mix that changes every line
ALLOWED = list(ROTATION) + ["REF"]


def pick_style(mood: str, seed: str = "", state: dict | None = None) -> dict:
    forced = os.environ.get("CAPTION_STYLE", "").strip().upper()
    if forced in STYLES and forced not in BANNED_STYLES and forced != "REF":
        return STYLES[forced]
    if os.environ.get("SKY_REF_CAPTIONS", "1") != "0":
        return {**STYLES["REF"], "seed": seed or "x"}
    sid = next_style_id(mood, load_style_state() if state is None else state, seed)
    if sid in BANNED_STYLES:                       # can not happen; belt and braces so R00 never ships
        sid = ROTATION[0]
    return STYLES[sid]


def mark_style_used(sid: str, path: Path = USED_STYLES) -> dict:
    """Record the style of a finished edit (committed back by the workflow, like config/used_songs.json)."""
    import json
    if sid not in ROTATION:
        return load_style_state(path)
    st = advance(load_style_state(path), sid)
    Path(path).write_text(json.dumps(st, indent=1) + "\n")
    return st


def clean_word(w: str) -> str:
    return re.sub(r"[^A-Za-z0-9'?!.,]", "", w).upper().rstrip(".,")


_FONT_CACHE: dict = {}


def _font(name: str, size: int):
    from PIL import ImageFont
    key = (name, size)
    if key not in _FONT_CACHE:
        f = ImageFont.truetype(str(FONTS[name]), size)
        if name in FONT_AXES:
            try:
                f.set_variation_by_axes(FONT_AXES[name])
            except Exception:
                pass
        _FONT_CACHE[key] = f
    return _FONT_CACHE[key]


# Caption text sizes on the 1080x1350 frame, matched to the reference edits (ref1/ref2: caption cap height
# ~5-6% of the frame, ~45-70 px keys on 1080 wide). Never bigger than this, never unreadably small.
SIZE_LIMITS = {"filler": (26, 46), "key": (40, 74), "punch": (50, 86)}   # BiBi Dec 9: captions ~22% smaller
BASE_FRAC = 0.48      # size_h = W * BASE_FRAC (was 0.62; BiBi Dec 9 "caption bade bekar lagte")
WORDS_SCALE = {1: 1.22, 2: 1.1, 3: 1.0}   # fewer words -> bigger, 4 words -> 0.92


def clamp_size(px: float, kind: str) -> int:
    lo, hi = SIZE_LIMITS[kind]
    return int(min(max(px, lo), hi))


def free_width(main, pat, W: int) -> float:
    """Width available beside the speaker's face (pro-edit puts the caption next to the speaker)."""
    margin = W * 0.05
    if not main:
        return W * 0.62
    fx = (main[0] + main[2]) / 2 * W
    fw = (main[2] - main[0]) * W
    right = W - margin - (fx + fw * pat["gap"])
    left = fx - fw * pat["gap"] - margin
    return max(W * 0.38, min(W * 0.62, max(left, right)))


def style_items(ch: list[dict], pat: dict, size_h: float, color_i: int, punch_i: int | None):
    """pro-edit style_items: filler words small + white, key words big + next palette colour."""
    items = []
    for w in ch:
        t = clean_word(w["word"])
        base = re.sub(r"[^a-z']", "", t.lower())
        t = apply_case(t, pat.get("case", "upper"), first=not items)
        is_punch = punch_i is not None and w.get("i") == punch_i
        if not t:
            continue
        if (base in FILLER or len(base) <= 2) and not is_punch:
            items.append({"t": t, "c": "#FFFFFF", "size": clamp_size(size_h * pat["filler"] * pat.get("fmul", 1.0), "filler"),
                          "small": True,
                          "s": w["s"], "e": w["e"]})
        else:
            col = (255, 46, 60) if is_punch else tuple(pat["keys"][color_i % len(pat["keys"])])
            color_i += 1
            size = clamp_size(size_h * (pat["key"] if len(base) <= 8 else pat["key_long"]) * (1.25 if is_punch else 1.0)
                              * pat.get("kmul", 1.0), "punch" if (is_punch or pat.get("look") == "stack") else "key")
            items.append({"t": t, "c": "#%02X%02X%02X" % col, "size": size, "small": False, "s": w["s"], "e": w["e"],
                          "punch": is_punch})
    if pat.get("look") == "stack":         # tiny stacked words + ONE giant word (the punch, else the last key word)
        keys = [it for it in items if not it["small"]]
        big = next((it for it in keys if it.get("punch")), keys[-1] if keys else None)
        for it in keys:
            if it is not big:
                it.update(small=True, c="#FFFFFF", size=clamp_size(size_h * pat["filler"] * pat.get("fmul", 1.0), "filler"))
    return items, color_i


def apply_case(t: str, case: str, first: bool = False) -> str:
    """clean_word gives CAPS; each typography style writes the words its own way."""
    if case == "lower":
        return t.lower()
    if case == "title":
        return t[:1] + t[1:].lower()
    if case == "sentence":
        return (t[:1] + t[1:].lower()) if first else (t if t == "I" or t.startswith("I'") else t.lower())
    return t


def layout_block(items: list[dict], font: str, look: str, ls: float = 0.0):
    """pro-edit render_block geometry: consecutive small words share a line, big words get their own."""
    lines, cur, cur_small = [], [], None
    per = FLOW_WORDS.get(look, 0)
    flow_w = 0.0
    for it in items:
        if per:                       # flow: up to `per` words per line, and never wider than ~40% of the frame
            bb = _font(font, it["size"]).getbbox(it["t"])
            ww = bb[2] - bb[0] + ls * it["size"] * len(it["t"]) + (WORD_EXTRA.get(look, 0) + 0.25) * it["size"]
            if cur and (len(cur) >= per or flow_w + ww > FLOW_MAX_W):
                lines.append(cur)
                cur, flow_w = [], 0.0
            cur.append(it)
            flow_w += ww
            continue
        if cur and (not it["small"] or not cur_small):
            lines.append(cur)
            cur = []
        cur.append(it)
        cur_small = it["small"]
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:
        widths, lh = [], 0
        for it in ln:
            bb = _font(font, it["size"]).getbbox(it["t"])
            widths.append(bb[2] - bb[0] + ls * it["size"] * len(it["t"]) + WORD_EXTRA.get(look, 0) * it["size"])
            lh = max(lh, bb[3])
        sp = int(max(it["size"] for it in ln) * 0.25)
        out.append({"words": ln, "w": sum(widths) + sp * (len(ln) - 1), "h": lh, "sp": sp})
    pad = 40 if look == "glow" else BLOCK_PAD.get(look, 24)
    bw = max(l["w"] for l in out) + pad * 2
    bh = sum(l["h"] for l in out) + 6 * (len(out) - 1) + pad * 2
    return out, bw, bh, pad




def state_from_results(results_dir: Path | None) -> dict:
    """Rotation state rebuilt from the committed results/*.json ("typo_style" of every rendered Short, oldest
    first by slot / time), so no extra state file has to be committed by the render workflow."""
    import json
    rows = []
    if results_dir and Path(results_dir).exists():
        for p in Path(results_dir).glob("*.json"):
            try:
                r = json.loads(p.read_text())
            except Exception:
                continue
            sid = r.get("typo_style") if isinstance(r, dict) else None
            if isinstance(sid, str) and sid in ROTATION:
                rows.append((str(r.get("at") or r.get("slot") or ""), p.name, sid))
    st = {"cycle": [], "history": []}
    for _, _, sid in sorted(rows):
        st = advance(st, sid)
    return st
