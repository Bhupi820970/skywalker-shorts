"""Check a movie / anime / webseries file's real frames before it is used.

BiBi Dec 24: when a file is searched, look at the picture itself.
Reject burned-in subtitles (any language), theater / cam prints, and any
site or channel logo printed on the movie. Filename tags alone are not enough.
If the picture cannot be read, the file is not treated as clean.
"""
import os, re, subprocess, tempfile, shutil

_ARABIC = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_CJK = re.compile(r"[\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")
_WORD = re.compile(r"[A-Za-z]{2,}")
CAM_RE = re.compile(
    r"(?<![a-z0-9])(?:hd)?(?:cam|camrip|hdcam|hdcamrip|ts|hdts|tsrip|hdtsrip|telesync|telecine|tc|scr|screener|dvdscr|workprint|wp)(?![a-z0-9])",
    re.I,
)
SITE_RE = re.compile(
    r"(?<![a-z0-9])(?:1xbet|melbet|mostbet|stake|parimatch|betwinner|bet365|4rabet|fairplay|lotus365|games?[\s._-]?site|filmyzilla|vegamovies|bollyflix|hdhub4u|mkvcinemas|khatrimaza|mp4moviez|1tamilmv|tamilrockers|skymovieshd)(?![a-z0-9])",
    re.I,
)
FRACTIONS = (0.18, 0.32, 0.46, 0.60, 0.74, 0.86)


def filename_bad_print(name):
    t = re.sub(r"[._\-\[\]()]+", " ", str(name or ""))
    m = CAM_RE.search(t)
    return m.group(0).lower() if m else None


def filename_site_logo(name):
    t = re.sub(r"[._\-\[\]()]+", " ", str(name or ""))
    m = SITE_RE.search(t)
    return m.group(0).lower() if m else None


def _duration(src):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(src)],
            capture_output=True, text=True, timeout=120,
        ).stdout
        import json
        return float((json.loads(out or "{}").get("format") or {}).get("duration") or 0)
    except Exception:
        return 0.0


def _grab(src, t, dest):
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, float(t)):.2f}", "-i", str(src),
             "-frames:v", "1", "-vf", "scale=960:-2", "-q:v", "3", dest],
            capture_output=True, timeout=90,
        )
    except Exception:
        return False
    return os.path.exists(dest) and os.path.getsize(dest) > 0


def _ocr(path, lang, psm="6"):
    try:
        r = subprocess.run(
            ["tesseract", path, "stdout", "-l", lang, "--psm", psm],
            capture_output=True, text=True, timeout=40,
        )
        return r.stdout or ""
    except Exception:
        return ""


def _langs():
    try:
        out = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""
    have = set(out.split())
    want = [x for x in ("eng", "fas", "ara", "urd", "hin", "kor", "chi_sim") if x in have]
    return "+".join(want)


def _content(im):
    import numpy as np
    g = im.mean(axis=2) if im.ndim == 3 else im
    rows = np.where(g.mean(axis=1) > 16)[0]
    if len(rows) < 20:
        return im
    return im[int(rows[0]):int(rows[-1]) + 1]


def _bottom(im):
    h = im.shape[0]
    return im[int(h * 0.76):]


def _corners(im):
    h, w = im.shape[:2]
    ch, cw = max(8, int(h * 0.22)), max(8, int(w * 0.28))
    return [
        im[0:ch, 0:cw],
        im[0:ch, w - cw:w],
        im[h - ch:h, 0:cw],
        im[h - ch:h, w - cw:w],
    ]


def _arabic_count(text):
    return len(_ARABIC.findall(text or ""))


def _cjk_count(text):
    return len(_CJK.findall(text or ""))


def _latin_subtitle_line(text):
    """A bottom horizontal line with real spoken-style words, not random OCR crumbs."""
    for ln in (text or "").splitlines():
        words = _WORD.findall(ln)
        real = [w for w in words if len(w) >= 3 and re.search(r"[aeiouyAEIOUY]", w)]
        if len(words) >= 4 and len(real) >= 2 and sum(len(w) for w in words) >= 16:
            return True
    return False


def inspect_image(path, lang):
    import cv2
    im = cv2.imread(path)
    if im is None:
        return None
    im = _content(im)
    bot = _bottom(im)
    fd, tmp = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    try:
        cv2.imwrite(tmp, bot)
        text = _ocr(tmp, lang, "6")
        text2 = _ocr(tmp, lang, "11")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    hit = None
    for t_pass in (text, text2):
        if _arabic_count(t_pass) >= 6:
            hit = "hardsub"; break
        if _cjk_count(t_pass) >= 4:
            hit = "hardsub"; break
        if _latin_subtitle_line(t_pass):
            hit = "hardsub"; break
    text = text + "\n" + text2
    logo = False
    for c in _corners(im):
        fd, tmp = tempfile.mkstemp(suffix=".jpg")
        os.close(fd)
        try:
            cv2.imwrite(tmp, c)
            ct = _ocr(tmp, "eng", "6")
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        if filename_site_logo(ct) or re.search(r"\b(www\.|\.com|\.net|download|torrent)\b", ct or "", re.I):
            logo = True
    return {"hardsub": hit == "hardsub", "logo_text": logo, "text": text}


def check_source(src, name=""):
    """Return (ok, reason). ok False means do not use this file.
    reason is hardsub, cam, logo, or unread."""
    if filename_bad_print(name):
        return False, "cam"
    if filename_site_logo(name):
        return False, "logo"
    lang = _langs()
    if not lang or shutil.which("tesseract") is None:
        return False, "unread"
    dur = _duration(src)
    if dur <= 0:
        return False, "unread"
    tmp = tempfile.mkdtemp(prefix="sqc_")
    frames = []
    try:
        for n, f in enumerate(FRACTIONS):
            p = os.path.join(tmp, f"f{n}.jpg")
            if _grab(src, dur * f, p):
                frames.append(p)
        if len(frames) < 3:
            return False, "unread"
        hard = 0
        logo = 0
        readable = 0
        for p in frames:
            info = inspect_image(p, lang)
            if info is None:
                continue
            readable += 1
            if info["hardsub"]:
                hard += 1
            if info["logo_text"]:
                logo += 1
        if readable < 3:
            return False, "unread"
        if hard >= 2:
            return False, "hardsub"
        if logo >= 2:
            return False, "logo"
        return True, "ok"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _corner_overlay(paths):
    """A small logo that stays in the same corner while the scene changes."""
    try:
        import cv2
        import numpy as np
    except Exception:
        return False
    ims = []
    for p in paths:
        im = cv2.imread(p)
        if im is None:
            continue
        im = _content(im)
        ims.append(cv2.resize(im, (480, 270)))
    if len(ims) < 4:
        return False
    grays = [cv2.cvtColor(im, cv2.COLOR_BGR2GRAY).astype("float32") for im in ims]
    stack = np.stack(grays, axis=0)
    std = stack.std(axis=0)
    med = np.median(stack, axis=0)
    h, w = std.shape
    center_motion = float(std[int(h * 0.3):int(h * 0.7), int(w * 0.3):int(w * 0.7)].mean())
    if center_motion < 6:
        return False
    ch, cw = int(h * 0.20), int(w * 0.22)
    corners = (
        std[0:ch, 0:cw],
        std[0:ch, w - cw:w],
        std[h - ch:h, 0:cw],
        std[h - ch:h, w - cw:w],
    )
    meds = (
        med[0:ch, 0:cw],
        med[0:ch, w - cw:w],
        med[h - ch:h, 0:cw],
        med[h - ch:h, w - cw:w],
    )
    for s, m in zip(corners, meds):
        # static bright-enough detail in a corner
        edges = cv2.Canny(m.astype("uint8"), 60, 140)
        static = (s < 6.0) & (edges > 0)
        frac = float(static.mean())
        if 0.02 <= frac <= 0.25 and float(m.mean()) > 40:
            return True
    return False
