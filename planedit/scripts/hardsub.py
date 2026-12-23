import re, json, subprocess
import os

_B = r"(?<![a-z0-9])"
_E = r"(?![a-z0-9])"
_S = r"[\s._\-\[\]()]*"          # separators inside a release tag: ".", "_", "-", " ", brackets
_MARKERS = [
    r"hard" + _S + r"sub(?:s|bed)?",        # hardsub, hardsubs, hardsubbed, hard.sub, hard_sub
    r"h" + _S + r"sub(?:s|bed)?",           # hsub
    r"hard" + _S + r"coded",
    r"hc",                                  # standalone token only: Movie.2024.HC.HDRip
    r"kor" + _S + r"subs?",
    r"farsi" + _S + r"(?:subs?)?", r"persian" + _S + r"(?:subs?)?", r"zirnevis",
    r"arabic" + _S + r"subs?",
    r"urdu" + _S + r"subs?",
    r"chinese" + _S + r"subs?",
    r"ch" + _S + r"subs?",
    r"c" + _S + r"subs?",
    r"subs?" + _S + r"farsi",
    r"subbed" + _S + r"hc",
    r"burn(?:ed|t)?" + _S + r"(?:in)?" + _S + r"subs?",   # burnsub, burned subs, burnt-in subs
    r"burned",                                # burned / burned.in
]
HARDSUB_RE = re.compile("|".join(_B + "(?:" + m + ")" + _E for m in _MARKERS), re.I)


def filename_has_hardsub(name):
    """True when the file name / caption carries a burned-in subtitle release marker."""
    t = str(name or "")
    if not t.strip():
        return False
    return bool(HARDSUB_RE.search(t))


def metadata_text(src, timeout=60):
    """container + stream tags (title, comment, description, handler) of a local file or stream URL; '' on any error."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(src)],
                             capture_output=True, text=True, timeout=timeout).stdout
        j = json.loads(out or "{}")
    except Exception:
        return ""
    vals = []
    for d in [j.get("format") or {}] + list(j.get("streams") or []):
        for k, v in (d.get("tags") or {}).items():
            if k.lower() in ("title", "comment", "description", "synopsis", "handler_name"):
                vals.append(str(v))
    return " ".join(vals)


def metadata_has_hardsub(src, timeout=60):
    return filename_has_hardsub(metadata_text(src, timeout))


# ---------------- visual check of the real video frames (vision, multi-key) ----------------
HSUB_PROMPT = ("Look at these bottom-frame crops from a video. Do 2 or more frames show burned-in/hardcoded subtitles "
               "(text in English, Persian, Urdu, Arabic, Chinese, Korean, Hindi, or any language) baked into the bottom of "
               "the video? Ignore tiny corner channel logos or end credits. Answer JSON: {\"hardsub\": true/false, \"reason\": \"...\"}")
HSUB_FRACTIONS = (0.15, 0.30, 0.45, 0.60, 0.75, 0.88)   # spread across the film, away from the very start / end credits
HSUB_BUDGET = 120.0


def _duration(src):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(src)],
                             capture_output=True, text=True, timeout=120).stdout
        return float((json.loads(out or "{}").get("format") or {}).get("duration") or 0)
    except Exception:
        return 0.0


def bottom_crops(src, sample_times=None, out_dir=None, timeout=90):
    """4-6 frames spread over the film, each cropped to the bottom 35% (subtitle zone), stacked into ONE JPEG.
    Returns the sheet path, or None when fewer than 2 frames could be read."""
    import tempfile
    out_dir = out_dir or tempfile.mkdtemp(prefix="hsub_")
    os.makedirs(out_dir, exist_ok=True)
    if not sample_times:
        dur = _duration(src)
        if dur <= 0:
            return None
        sample_times = [dur * f for f in HSUB_FRACTIONS]
    frames = []
    for n, t in enumerate(list(sample_times)[:6]):
        p = os.path.join(out_dir, f"b{n}.jpg")
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, float(t)):.2f}", "-i", str(src), "-frames:v", "1",
                            "-vf", "crop=iw:ih*0.35:0:ih*0.65,scale=640:-2", "-q:v", "4", p],
                           capture_output=True, timeout=timeout)
        except Exception:
            continue
        if os.path.exists(p) and os.path.getsize(p) > 0:
            frames.append(p)
    if len(frames) < 2:
        return None
    sheet = os.path.join(out_dir, "sheet.jpg")
    try:
        from PIL import Image
        ims = [Image.open(p).convert("RGB") for p in frames]
        w = max(i.width for i in ims)
        sh = Image.new("RGB", (w, sum(i.height for i in ims) + 4 * (len(ims) - 1)), (255, 0, 0))
        y = 0
        for i in ims:
            sh.paste(i, (0, y)); y += i.height + 4
        sh.save(sheet, quality=75)
    except Exception:
        return None
    return sheet


def has_burned_in_subtitles(video_path, sample_times=None, env=None, post=None, sheet_path=None):
    """True only when the vision model clearly says 2+ sampled bottom crops carry burned-in subtitles.
    No keys, quota / API errors, unreadable frames or a bad answer -> False (never blocks or crashes a run)."""
    import base64, time
    try:
        import ai_scene_finder as AI
    except Exception:
        return False
    try:
        if not AI.keys(env)["gemini"] or str((os.environ if env is None else env).get("HSUB_VISION", "1")) == "0":
            return False
        sheet = sheet_path or bottom_crops(video_path, sample_times)
        if not sheet or not os.path.exists(sheet):
            return False
        b64 = base64.b64encode(open(sheet, "rb").read()).decode()
    except Exception:
        return False
    body = {"contents": [{"role": "user", "parts": [{"text": HSUB_PROMPT},
                                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 200}}
    post = post or AI._http
    t_end = time.monotonic() + HSUB_BUDGET
    try:
        for prov, i, key, mdl in AI.gemini_attempts(env):
            if time.monotonic() > t_end:
                break
            if AI._is_dead(prov, i, mdl):
                continue
            try:
                code, txt = post(AI.GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
                AI._classify(code, txt)
                j = json.loads(txt)
                raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
            except AI.KeyBad:
                AI._DEAD.add((prov, i, "*")); continue
            except AI.ModelGone:
                AI._DEAD.add((prov, "*", mdl)); continue
            except (AI.TransientError, TimeoutError, ConnectionError, OSError):
                AI._mark_transient((prov, i, mdl)); continue
            except Exception:
                AI._DEAD.add((prov, i, mdl)); continue
            ans = AI.parse(raw)
            if isinstance(ans, dict) and isinstance(ans.get("hardsub"), bool):
                return ans["hardsub"]
    except Exception:
        return False
    return False
