"""Money-Talks look for plan renders (BiBi Dec 17): big bold serif words, keywords in their own colour with a soft
glow, white fillers, word-by-word pop on the real voice onset. 2-4 word chunks measured with the real font so nothing
clips; always INSIDE the real picture rows (never on letterbox bars), never over a face. Pure data in -> ASS text out."""
import os, re

# BiBi Dec 21 (Option 1): a STATIC Bold 700 cut of the serif caption font. The variable font made libass draw its
# default (Regular) instance, so real captions came out thinner than the approved preview.
FONT_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skycaps", "remotion", "public", "fonts", "PFD700.ttf")
FONT_NAME = "PFD700"
OPT1_FS = 112            # caption size at 2160 px wide (approved Option 1)
OPT1_TAGS = r"\bord3\blur1\shad3\3c&H000000&\4c&H000000&\3a&H40&\4a&H70&"   # outline 3, blur 1, shadow 3
PALETTE = ["#FFC300", "#FF3B5C", "#22D3EE", "#FF8C00", "#A855F7", "#22C55E"]
STOP = set("the a an and or but to of in on at for with from this that these those is are was were be been am i you he she "
           "it we they me him her us them my your his its our their not no yes do does did have has had will would can "
           "could should just so if then than what when where who why how all any there here very really gonna wanna "
           "got get like know think dont im youre thats its well okay oh yeah hey".split())

def ass_c(hexrgb, a=0):
    h = hexrgb.lstrip("#"); return f"&H{a:02X}{h[4:6]}{h[2:4]}{h[0:2]}&"

def ts(t):
    t = max(0.0, t); h = int(t // 3600); m = int(t % 3600 // 60); s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"

def esc(t): return t.replace("{", "(").replace("}", ")").replace("\\", "")

_F = {}
def text_w(txt, fs):
    try:
        from PIL import ImageFont
        if fs not in _F:
            _F[fs] = ImageFont.truetype(FONT_FILE, fs)
        return _F[fs].getlength(txt.upper()) * 1.06 + 2 * 28
    except Exception:
        return 0.62 * fs * len(txt) + 56

def _key(w): return re.sub(r"[^a-z0-9]", "", w.lower())

def chunks_of(words, fs, maxw):
    """words: [(text, t0, t1)] -> 2-4 word chunks, broken at punctuation / pauses, each fitting maxw."""
    out, cur = [], []
    for k, w in enumerate(words):
        if cur and w[1] - cur[-1][2] > 0.6: out.append(cur); cur = []
        cur.append(w)
        left = len(words) - k - 1
        brk = len(cur) >= 4 or (len(cur) >= 2 and re.search(r"[,.?!]$", w[0]) and left != 1) or \
              (len(cur) >= 3 and left in (2, 3) and len(cur) + left > 4)
        if brk and left: out.append(cur); cur = []
    if cur: out.append(cur)
    fin = []
    for c in out:
        while c:
            n = len(c)
            while n > 1 and text_w(" ".join(x[0] for x in c[:n]), fs) > maxw: n -= 1
            fin.append(c[:n]); c = c[n:]
    return fin

def colours(chunk, hl, pi):
    """only the planned highlight words are coloured; a chunk without one stays fully white (no automatic colour)."""
    return [hl.get(_key(w[0])) or "#FFFFFF" for w in chunk]

def place(faces, bx, p0, p1, bw, tw, th, M=60):
    """BiBi Dec 20: captions live ONLY in the bottom band of the picture, centred: never mid-frame or at the top
    (moving them up to dodge a face put them right on faces). Returns (x, y, face_overlap)."""
    # BiBi Dec 17 fix: th is the FULL drawn height (glyph asc+desc, 112% pop, glow border, blur, shadow) -> keep a
    # generous safe pad so no letter can ever touch/cross the bottom (or top) border of the picture
    sp = max(36, int(round(bw * 0.022)))
    lo, hi = p1 - sp - th / 2, p0 + sp + th / 2
    cx = bx + bw / 2
    cands = [(cx, lo)]
    best, bo = None, 1e18
    for x, y in cands:
        x = min(max(x, bx + M + tw / 2), bx + bw - M - tw / 2)
        y = min(max(y, p0 + th / 2 + sp), p1 - th / 2 - sp)
        a = (x - tw / 2, y - th / 2, x + tw / 2, y + th / 2)
        ov = sum(max(0, min(a[2], f[0] + f[2]) - max(a[0], f[0])) * max(0, min(a[3], f[1] + f[3]) - max(a[1], f[1])) for f in faces)
        if ov <= 0: return x, y, 0
        if ov < bo: best, bo = (x, y), ov
    return best[0], best[1], bo

# BiBi Dec 18: selectable caption look (plan caption_engine.caption_fx / env CAPTION_FX). "current" = old heavy-glow look; default is now "minimal_pro" (BiBi picked option 4, Dec 18).
FX = ("current", "soft_glow", "clean_shadow", "thin_outline", "minimal_pro", "cinematic_box")

def _layers(fx, body, pos, sc):
    """ASS layers for one caption state. body = coloured words (\1c + \3c + \alpha per word). sc = canvas scale (1.0 at 2160 px).
    Per-word tags are injected right after each visible word's \alpha reset so they really apply."""
    plain = re.sub(r"\\3c&H[0-9A-F]+&?", "", body)          # per-word outline colour removed (ass_c has no trailing &)
    legacy = re.sub(r"\\3c&H[0-9A-F]+&", "", body)          # "current" kept byte-identical to the old output
    r = lambda v: max(1, int(round(v * sc)))
    inj = lambda b, tags: b.replace("\\alpha&H00&", "\\alpha&H00&" + tags)
    if fx == "soft_glow":       # same look, glow ~35 % of before: thinner, softer, mostly transparent halo
        return [f"{pos}{{\\bord{r(5)}\\blur{r(8)}\\shad0}}" + inj(body, "\\3a&H9C&"),
                f"{pos}{{\\bord{r(2)}\\shad{r(4)}\\4c&H000000&\\3c&H101010&}}" + inj(plain, "\\4a&H70&")]
    if fx == "clean_shadow":    # no glow: crisp text, soft blurred drop shadow
        sh = re.sub(r"\\1c&H[0-9A-F]+&?", "", plain).replace("\\alpha&H00&", "\\alpha&H50&\\1c&H000000&")
        o = r(5)
        pos2 = re.sub(r"\\pos\((\d+),(\d+)\)", lambda m_: f"\\pos({int(m_.group(1)) + o},{int(m_.group(2)) + o})", pos)
        return [f"{pos2}{{\\bord0\\shad0\\blur{r(8)}}}" + sh, f"{pos}{{\\bord0\\shad0}}{plain}"]
    if fx == "thin_outline":    # no glow: thin dark outline only
        return [f"{pos}{{\\bord{r(3)}\\blur{r(1)}\\shad0\\3c&H0A0A0A&}}{plain}"]
    if fx == "minimal_pro":     # BiBi Dec 21 Option 1: bold white serif, black outline 3 + blur 1 + shadow 3, keyword colour only
        return [f"{pos}{{{OPT1_TAGS}}}{plain}"]
    if fx == "cinematic_box":   # semi-transparent dark box behind the line (BorderStyle 3), no glow
        return [f"{pos}{{\\bord{r(18)}\\shad0\\3c&H000000&}}" + inj(plain, "\\3c&H000000&\\3a&H58&\\4c&H000000&\\4a&H58&")]
    return [f"{pos}{{\\bord11\\blur16\\shad0}}{body}",
            f"{pos}{{\\bord3\\shad5\\4c&H000000&\\3c&H101010&}}{legacy}"]

BOTTOM_BAND_MIN = 0.80   # detected picture bottom above this share of the box = a dark scene, not a letterbox bar

def _style_pad(fx, sc):
    """Vertical outline/blur/shadow padding (px) for the active caption style."""
    r = lambda v: max(1, int(round(v * sc)))
    if fx == "minimal_pro":   return 2 * (3 + 1) + 3
    if fx == "thin_outline":  return 2 * (r(3) + r(1))
    if fx == "soft_glow":     return 2 * (r(5) + r(8)) + r(4)
    if fx == "clean_shadow":  return 2 * r(8) + r(5)
    if fx == "cinematic_box": return 2 * r(18)
    return 2 * (11 + 16) + 5  # "current" legacy heavy glow

def build(words, path, box, pic_rows, faces_at, highlight=None, W=2160, H=3840, fx="minimal_pro", side_clear=0, phrase_mode=False):
    """words: [{'t0','t1','word'}] on the final timeline. box=(bx,by,bw,bh) canvas px, pic_rows=(r0,r1) inside the box.
    faces_at(t) -> [(x,y,w,h)] canvas px. highlight: {word: '#RRGGBB'}. Returns QA rows."""
    bx, by, bw, bh = box
    fx = fx if fx in FX else "minimal_pro"
    p0, p1 = by + pic_rows[0], by + pic_rows[1]
    if p1 < by + bh * BOTTOM_BAND_MIN: p1 = by + bh        # dark lower frame rows are still picture
    if p0 > by + bh * (1 - BOTTOM_BAND_MIN): p0 = by
    M = max(60, int(side_clear or 0))                       # keeps centred captions clear of the corner logo
    fs = max(48, min(int(round(OPT1_FS * W / 2160.0)), int((p1 - p0) * 0.14)))
    # real rendered extent: line box ~1.25*fs (ascenders+descenders) scaled by the 112% pop, + active style border/blur/shadow
    th = fs * 1.25 * 1.12 + _style_pad(fx, W / 2160.0)
    hl = {_key(k): v for k, v in (highlight or {}).items()}
    ws, prev = [], -1.0
    for w in words:
        if not str(w.get("word", "")).strip(): continue
        a = max(float(w["t0"]), prev + 0.06)
        ws.append((w["word"], a, max(float(w["t1"]), a + 0.12), bool(w.get("phrase"))))
        prev = a
    ch = chunks_of(ws, fs, bw - 2 * M)
    ev, rows, pi = [], [], [0]
    # BiBi Dec 18: captions must not jump up and down. Choose one position for the whole edit,
    # using all faces seen while captions are shown, and keep every caption at that same spot.
    all_faces = []
    for c in ch:
        a0 = c[0][1]; e = c[-1][2] + 0.15
        for q in (0.0, 0.5, 1.0): all_faces += faces_at(a0 + (e - a0) * q) or []
    fixed_tw = max([text_w(" ".join(w[0] for w in c), fs) for c in ch] or [tw_default := 100])
    fixed_x, fixed_y, fixed_ov = place(all_faces, bx, p0, p1, bw, min(fixed_tw, bw - 2 * M), th, M)
    safe_max_w = max(120, bw - 2 * M)
    clipped_fixes = 0
    for n, c in enumerate(ch):
        a0 = c[0][1]; e = c[-1][2] + 0.15
        e = max(e, a0 + 0.1, c[-1][1] + 0.12)       # last word of a chunk always gets a visible slot
        if n + 1 < len(ch):                          # hard clamp AFTER the minimum: never overlap the next chunk
            ns_ = ch[n + 1][0][1]
            e = min(e, ns_ - 0.02)
            if e <= a0: e = min(max(a0 + 0.02, ns_ - 0.01), max(a0 + 0.005, ns_ - 0.005))
        txt = " ".join(w[0] for w in c)
        fs_c = fs
        tw = text_w(txt, fs_c)
        # Auto-check: never clip off-screen horizontally (e.g. single very long word)
        while tw > safe_max_w and fs_c > 40:
            fs_c = max(40, int(fs_c * 0.9))
            tw = text_w(txt, fs_c)
            clipped_fixes += 1
        x, y, ov = fixed_x, fixed_y, fixed_ov
        in_x = bool((bx + 20) <= (x - tw / 2) and (x + tw / 2) <= (bx + bw - 20))
        in_y = bool(p0 <= y - th / 2 and y + th / 2 <= p1)
        cols = colours(c, hl, pi)
        rows.append({"t0": round(a0, 2), "t1": round(e, 2), "x": round(x), "y": round(y), "w": round(tw), "face_ov": round(ov),
                     "in_pic": bool(in_x and in_y), "kw": sum(1 for k in cols if k != "#FFFFFF")})
        c_phrase = bool(phrase_mode) or any(len(w) > 3 and w[3] for w in c)
        for k in ([len(c) - 1] if c_phrase else range(len(c))):
            a = c[k][1]; b = c[k + 1][1] if k + 1 < len(c) else e
            if c_phrase: a, b = a0, e               # phrase captions: the whole chunk shows at once
            b = min(b, e); a = max(a, a0)
            if b <= a: continue
            parts = []
            for j, w in enumerate(c):
                t = esc(w[0].upper()); col = cols[j]
                if j > k: parts.append("{\\alpha&HFF&}" + t); continue
                pop = "{\\fscx112\\fscy112\\t(0,90,\\fscx100\\fscy100)}" if j == k else ""
                parts.append(pop + "{\\alpha&H00&\\1c" + ass_c(col) + "\\3c" + ass_c(col if col != "#FFFFFF" else "#202020") + "}" + t + "{\\fscx100\\fscy100}")
            body = " ".join(parts)
            pos = f"{{\\an5\\pos({x:.0f},{y:.0f})\\fn{FONT_NAME}\\b0\\fs{fs_c}\\q2}}"
            sty = "Box" if fx == "cinematic_box" else "Txt"
            for li, txt_ in enumerate(_layers(fx, body, pos, W / 2160.0)):
                ev.append(f"Dialogue: {li + 1},{ts(a)},{ts(b)},{sty},,0,0,0,,{txt_}")
    head = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Txt,{FONT_NAME},{fs},&H00F2F2F2,&H00F2F2F2,&H00101010,&H80000000,0,0,0,0,100,100,2,0,1,3,3,5,40,40,0,1\n"
            f"Style: Box,{FONT_NAME},{fs},&H00F2F2F2,&H00F2F2F2,&H58000000,&H58000000,0,0,0,0,100,100,2,0,3,18,0,5,40,40,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    open(path, "w").write(head + "\n".join(ev) + "\n")
    layout_qa = check_caption_layout(rows, box, (p0, p1), W, H, clipped_fixes=clipped_fixes)
    return {"font_px": fs, "pic_rows": [p0, p1], "chunks": rows, "layout_qa": layout_qa}

def check_caption_layout(rows, box, pic_bounds, W=2160, H=3840, clipped_fixes=0):
    """Auto-check caption layout: fixed (x,y) without up-down jumping, and all chunks inside safe bounds."""
    bx, by, bw, bh = box
    p0, p1 = pic_bounds
    xs = {r["x"] for r in rows}
    ys = {r["y"] for r in rows}
    jumping = len(xs) > 1 or len(ys) > 1
    out_of_bounds = sum(1 for r in rows if not r.get("in_pic", True) or r["x"] - r["w"] / 2 < max(0, bx) or r["x"] + r["w"] / 2 > min(W, bx + bw))
    fixed_pos = [rows[0]["x"], rows[0]["y"]] if rows else None
    return {
        "ok": (not jumping) and (out_of_bounds == 0),
        "fixed_pos": fixed_pos,
        "jumping": jumping,
        "out_of_bounds": out_of_bounds,
        "clipped_fixes": clipped_fixes,
        "n_chunks": len(rows),
    }

def pic_rows(video, h):
    """rows of the box video that really hold picture (graded bars are flat, not pure black)."""
    try:
        import cv2, numpy as np
        cap = cv2.VideoCapture(video); n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1; acc = None
        for k in range(16):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * (k + 0.5) / 16)); ok, f = cap.read()
            if not ok: continue
            r = f.astype(float).mean(axis=2).std(axis=1); acc = r if acc is None else np.maximum(acc, r)
        cap.release()
        ys = np.where(acc > 6)[0] if acc is not None else []
        if len(ys) and ys.max() - ys.min() > h * 0.4: return (int(ys.min()), int(ys.max()) + 1)
    except Exception:
        pass
    return (0, h)
