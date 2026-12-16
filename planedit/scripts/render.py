"""Render the daily vertical 4K short. Never crops the movie frame (fit + blurred background)."""
import os, sys, re, json, math, glob, asyncio, random, subprocess
sys.path.insert(0, os.path.dirname(__file__))
from common import log, note, run, norm, load_enc, save_enc, enc_bytes, dec_bytes, write_report, ROOT

W, H, FPS = 1080, 1920, 60          # work canvas; final = 2x
FG = 0.94                           # movie width share (zoom max 1.06 -> never cut)
WORK = "work"; os.makedirs(WORK, exist_ok=True)

def probe(p):
    j = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p]))
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    return j, int(v["width"]), int(v["height"])

_AMAP_CACHE = {}
def eng_audio_map(p):
    """Pick English audio stream if present (avoids Hindi/Japanese track 0 on dual-audio files), else 0:a:0."""
    if p in _AMAP_CACHE: return _AMAP_CACHE[p]
    try:
        j = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-select_streams", "a", "-of", "json", p]))
        ast = j.get("streams") or []
        def score(st):
            tags = {k.lower(): str(v).lower() for k, v in (st.get("tags") or {}).items()}
            lang = tags.get("language", "")
            title = tags.get("title", "")
            is_eng = lang in ("eng", "en", "english") or ("eng" in title)
            bad_t = any(w in title for w in ("commentary", "descriptive", "director", "audio description"))
            return (1 if (is_eng and not bad_t) else 0, 1 if is_eng else 0, -int(st.get("index", 0)))
        if ast:
            best = max(ast, key=score)
            if score(best)[1] == 1:
                _AMAP_CACHE[p] = f"0:{best['index']}"
                return _AMAP_CACHE[p]
    except Exception:
        pass
    _AMAP_CACHE[p] = "0:a:0"
    return "0:a:0"

def ts(s):
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?\s*", s)
    if not m: return None
    h, mi, se, fr = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + (float("0." + fr) if fr else 0)

# ---------- subtitles ----------
def get_subs(src, info, plan):
    if str(src).startswith("http"):   # streaming: embedded subs would need the whole file -> scenes are found by whisper on the plan windows
        log("S:stream"); return []
    import pysubs2
    text_codecs = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
    subs = [s for s in info["streams"] if s["codec_type"] == "subtitle" and s.get("codec_name") in text_codecs]
    subs.sort(key=lambda s: (0 if (s.get("tags", {}).get("language", "") in ("eng", "en")) else 1,
                             1 if "forced" in json.dumps(s.get("tags", {})).lower() else 0))
    out = os.path.join(WORK, "subs.srt")
    if subs:
        idx = [s["index"] for s in info["streams"]].index(subs[0]["index"])
        run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", f"0:{subs[0]['index']}", out])
        log("S:emb")
    elif os.environ.get("OPENSUBTITLES_API_KEY") and opensubs(plan, out):
        log("S:os")
    else:
        whisper(src, out); log("S:wh")
    ev = pysubs2.load(out)
    lines = []
    for e in ev:
        t = re.sub(r"\{[^}]*\}|<[^>]+>", "", e.text).replace("\\N", " ").strip()
        if t: lines.append((e.start / 1000, e.end / 1000, t))
    note(stage="subs", n=len(lines))
    return lines

def opensubs(plan, out):
    import urllib.request, urllib.parse
    try:
        h = {"Api-Key": os.environ["OPENSUBTITLES_API_KEY"], "User-Agent": "tgef v1", "Content-Type": "application/json"}
        q = urllib.parse.urlencode({"query": plan["title"], "languages": "en", **({"year": plan["year"]} if plan.get("year") else {})})
        r = json.load(urllib.request.urlopen(urllib.request.Request("https://api.opensubtitles.com/api/v1/subtitles?" + q, headers=h), timeout=30))
        fid = r["data"][0]["attributes"]["files"][0]["file_id"]
        d = json.load(urllib.request.urlopen(urllib.request.Request("https://api.opensubtitles.com/api/v1/download", data=json.dumps({"file_id": fid}).encode(), headers=h), timeout=30))
        open(out, "wb").write(urllib.request.urlopen(d["link"], timeout=60).read()); return True
    except Exception as e:
        note(stage="opensubs", err=type(e).__name__); return False

def whisper(src, out):
    from faster_whisper import WhisperModel
    wav = os.path.join(WORK, "a.wav")
    run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", eng_audio_map(src), "-ac", "1", "-ar", "16000", wav])
    m = WhisperModel("tiny.en", device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    import soundfile as sf
    arr, _sr = sf.read(wav, dtype="float32")
    segs, _ = m.transcribe(arr, vad_filter=True, beam_size=1, language="en")
    def f(t): return f"{int(t//3600):02d}:{int(t%3600//60):02d}:{int(t%60):02d},{int(t*1000%1000):03d}"
    with open(out, "w") as fh:
        for i, s in enumerate(segs, 1):
            fh.write(f"{i}\n{f(s.start)} --> {f(s.end)}\n{s.text.strip()}\n\n")
    os.remove(wav)

def find_line(lines, cue, after=0.0, before=1e9):
    from rapidfuzz import fuzz
    c = norm(cue); best = (0, None)
    for i in range(len(lines)):
        if lines[i][0] < after or lines[i][0] > before: continue
        for k in (1, 2, 3):
            if i + k > len(lines): break
            txt = norm(" ".join(l[2] for l in lines[i:i + k]))
            sc = fuzz.partial_ratio(c, txt) if len(c) < len(txt) else fuzz.ratio(c, txt)
            if sc > best[0]: best = (sc, (i, i + k - 1))
    return best if best[0] >= 70 else (best[0], None)

_WM = None
def scene_words(clip):
    """word timestamps (relative to clip) via faster-whisper; [] on failure"""
    global _WM
    try:
        from faster_whisper import WhisperModel
        if _WM is None: _WM = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
        wav = clip + ".wav"
        run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-ac", "1", "-ar", "16000", wav])
        import soundfile as sf
        arr, _sr = sf.read(wav, dtype="float32")
        segs, _ = _WM.transcribe(arr, word_timestamps=True, beam_size=1, language="en")
        out = [(w.start, w.end, w.word.strip()) for s in segs for w in (s.words or []) if w.word.strip()]
        os.remove(wav); return out
    except Exception as e:
        note(stage="words", err=f"{type(e).__name__}: {str(e)[:200]}")
        if os.path.exists(clip + ".wav"): os.remove(clip + ".wav")
        return []

def crop_window(clip, focus="auto_face"):
    """9:16 window at full height that contains EVERY detected face in the shot; None -> caller keeps no-crop."""
    try:
        import cv2
        _, w, h = probe(clip)
        cw = int(h * 9 / 16) // 2 * 2
        if cw >= w: return None
        dur = float(json.loads(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", clip]))["format"]["duration"])
        casc = [cv2.CascadeClassifier(cv2.data.haarcascades + n) for n in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml")]
        boxes = []; frames = 0
        for i in range(8):
            t = dur * (i + 0.5) / 8
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", clip, "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                                 capture_output=True).stdout
            if len(raw) < w * h: continue
            import numpy as np
            g = np.frombuffer(raw[:w * h], np.uint8).reshape(h, w); frames += 1
            for c in casc:
                for (x, y, bw, bh) in c.detectMultiScale(g, 1.1, 6, minSize=(h // 12, h // 12)):
                    boxes.append((x, x + bw))
        if frames < 4 or not boxes: return None            # detection failed -> no crop
        lo = min(b[0] for b in boxes); hi = max(b[1] for b in boxes)
        margin = int(cw * 0.08)
        if hi - lo + 2 * margin > cw: return None           # faces can't all fit -> no crop
        cx = {"left": lo + cw // 2 - margin, "right": hi - cw // 2 + margin}.get(focus, (lo + hi) // 2)
        x = max(0, min(w - cw, cx - cw // 2))
        x = max(min(x, lo - margin), hi + margin - cw); x = max(0, min(w - cw, x))
        if lo < x or hi > x + cw: return None
        return (cw, h, int(x), 0)
    except Exception as e:
        note(stage="crop_window", err=f"{type(e).__name__}: {str(e)[:200]}"); return None

# ---------- beats ----------
def beats_of(song):
    import librosa, numpy as np
    y, sr = librosa.load(song, sr=22050, mono=True)
    tempo, bf = librosa.beat.beat_track(y=y, sr=sr)
    bt = librosa.frames_to_time(bf, sr=sr)
    return float(np.atleast_1d(tempo)[0]), [float(b) for b in bt], len(y) / sr

# ---------- cutting ----------
BARS = {}
def bars(src):
    """detect baked-in black letterbox bars (pure black rows) so they are not shown twice; content is never cut"""
    if src in BARS: return BARS[src]
    _, w, h = probe(src); best = None
    try:
        dur = float(json.loads(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", src]))["format"]["duration"])
        found = []
        for f in (0.2, 0.4, 0.6, 0.8):
            r = subprocess.run(["ffmpeg", "-ss", f"{dur * f:.1f}", "-i", src, "-t", "6", "-vf", "cropdetect=limit=16:round=2:reset=0", "-an", "-f", "null", "-"],
                               capture_output=True, text=True, timeout=120).stderr
            m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r)
            if m: found.append(tuple(int(x) for x in m[-1]))
        if found:
            ch = max(f[1] for f in found)                  # keep the TALLEST content seen (never cut real picture)
            if ch < h - 16 and ch > h * 0.5:
                best = f"crop={w}:{ch}:0:{(h - ch) // 2 // 2 * 2},"
    except Exception as e:
        note(stage="bars", err=type(e).__name__)
    BARS[src] = best or ""; note(stage="bars", crop=BARS[src]); return BARS[src]

def cut(src, start, dur, out, vol=1.0, extra=""):
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}",
         "-map", "0:v:0", "-map", eng_audio_map(src) + "?", "-vf", f"{bars(src)}scale=1920:-2:flags=lanczos,setsar=1{extra},fps=60,format=yuv420p",
         "-af", f"volume={vol},aresample=48000,aformat=channel_layouts=stereo",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-c:a", "aac", "-b:a", "256k", out])

def assemble(segs, out):
    lst = os.path.join(WORK, "list.txt")
    open(lst, "w").write("".join(f"file '{os.path.abspath(s)}'\n" for s in segs))
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", out])

# ---------- captions (ASS at 4K) ----------
def ass_time(t):
    t = max(0, t); return f"{int(t//3600)}:{int(t%3600//60):02d}:{int(t%60):02d}.{int(t*100%100):02d}"

def make_ass(cap_events, hook, highlight, style, fg_h4k, path, hook_in_ass=True, hook_sec=3.2, brackets=()):
    hl = {norm(w) for w in highlight}
    cy = 3840 // 2 + fg_h4k // 2 + 120
    glow = style != "minimal"
    hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 2160
PlayResY: 3840
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,Montserrat ExtraBold,128,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,2,0,1,9,4,8,120,120,{cy},1
Style: Glow,Montserrat ExtraBold,128,&H00FFFFFF,&H00FFFFFF,&H0000C8FF,&H00000000,1,0,0,0,100,100,2,0,1,22,0,8,120,120,{cy},1
Style: Note,Montserrat ExtraBold,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,2,0,1,6,3,8,140,140,{max(200, 3840 // 2 - fg_h4k // 2 - 170)},1
Style: Hook,Montserrat ExtraBold,150,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,2,0,1,10,5,8,140,140,560,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for (a, b, text) in cap_events:
        words = text.upper().split()
        if not words: continue
        chunks = [words[i:i + 3] for i in range(0, len(words), 3)]
        step = (b - a) / len(chunks)
        for j, ch in enumerate(chunks):
            s, e = a + j * step, a + (j + 1) * step
            txt = " ".join(("{\\c&H00D7FF&}" + w + "{\\c&HFFFFFF&}") if norm(w) in hl else w for w in ch)
            pop = "{\\fscx85\\fscy85\\t(0,90,\\fscx100\\fscy100)}"
            if glow: ev.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Glow,,0,0,0,,{{\\blur14\\alpha&H60&}}{pop}{txt}")
            ev.append(f"Dialogue: 1,{ass_time(s)},{ass_time(e)},Cap,,0,0,0,,{pop}{txt}")
    if hook and hook_in_ass:
        ev.append(f"Dialogue: 2,{ass_time(0)},{ass_time(hook_sec)},Hook,,0,0,0,,{{\\fad(120,200)\\blur1}}{hook.upper()}")
    for a, b, n in brackets:
        ev.append(f"Dialogue: 2,{ass_time(a)},{ass_time(min(b, a + 3))},Note,,0,0,0,,{{\\fad(100,150)}}({n.strip('()').upper()})")
    open(path, "w").write(hdr + "\n".join(ev) + "\n")

# ---------- text behind head (optional, time-boxed) ----------
def text_behind(canvas_in, canvas_out, hook, secs=3.0):
    import numpy as np, subprocess, cv2, mediapipe as mp
    from PIL import Image, ImageDraw, ImageFont, ImageFilter
    font = ImageFont.truetype(glob.glob("fonts/*ExtraBold*.ttf")[0], 120)
    txt = Image.new("RGBA", (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(txt)
    lines = []; cur = ""
    for w in hook.upper().split():
        if d.textlength((cur + " " + w).strip(), font=font) > W * 0.9: lines.append(cur); cur = w
        else: cur = (cur + " " + w).strip()
    lines.append(cur)
    y = int(H * 0.30)
    for ln in lines:
        x = (W - d.textlength(ln, font=font)) / 2
        d.text((x, y), ln, font=font, fill=(255, 255, 255, 255), stroke_width=6, stroke_fill=(0, 0, 0, 255)); y += 135
    glowl = txt.filter(ImageFilter.GaussianBlur(10))
    txta = np.array(Image.alpha_composite(glowl, txt)).astype(np.float32) / 255
    seg = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=1)
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", canvas_in, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", canvas_out], stdin=subprocess.PIPE)
    n = 0; fs = W * H * 3
    while True:
        b = dec.stdout.read(fs)
        if len(b) < fs: break
        if n < secs * FPS:
            f = np.frombuffer(b, np.uint8).reshape(H, W, 3).astype(np.float32) / 255
            m = seg.process((f * 255).astype(np.uint8)).segmentation_mask
            m = cv2.GaussianBlur(m, (9, 9), 0)[..., None]
            a = txta[..., 3:4] * min(1, n / 6)
            comp = f * (1 - a) + txta[..., :3] * a
            f = comp * (1 - m) + f * m
            b = (f * 255).astype(np.uint8).tobytes()
        enc.stdin.write(b); n += 1
    enc.stdin.close(); enc.wait(); dec.wait()
    if enc.returncode != 0: raise RuntimeError("tbh enc")

# ---------- main build ----------
def build(srcs, song, plan, cat_entry, out_path):
    audio = plan.get("audio") or {}
    dlg_lin = 10 ** (audio.get("dialogue_db", -18) / 20); mon_lin = 10 ** (audio.get("montage_db", -3) / 20)
    effects = set(plan.get("effects") or [])
    infos = {}; subs = {}
    for k, p in srcs.items():
        info, w, h = probe(p)
        if not (h >= 1080 or w >= 1920):
            log("Q:low"); raise RuntimeError(f"low res {w}x{h}")
        infos[k] = (info, w, h)
    log("Q:ok")
    def key(ep): return str(ep) if (ep is not None and str(ep) in srcs) else ("main" if "main" in srcs else next(iter(srcs)))
    # scenes
    scenes = []; notes = []; modes = []; zc = []
    for s in sorted(plan["scenes"], key=lambda s: s["order"]):
        k = key(s.get("episode"))
        if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan)
        L = subs[k]
        ap = ts(s["approx_time"]) if s.get("approx_time") else None
        sc1, r1 = find_line(L, s["dialogue_start_text"])
        if ap is not None and (not r1 or abs(L[r1[0]][0] - ap) > 180):
            sc1b, r1b = find_line(L, s["dialogue_start_text"], after=ap - 180, before=ap + 180)
            if r1b: sc1, r1 = sc1b, r1b
            elif not r1:
                L2 = [l for l in L if ap - 1 <= l[0] <= ap + 25]
                r1 = (L.index(L2[0]), L.index(L2[0])) if L2 else None; sc1 = -1
        if not r1: note(stage="match", miss="start", score=sc1); continue
        st = L[r1[0]][0]
        sc2, r2 = find_line(L, s["dialogue_end_text"], after=st, before=st + 60)
        en = L[r2[1]][1] if r2 else min(L[r1[1]][1] + 6, st + 20)
        pad = s.get("pad") or [0.35, 0.45]
        st, en = max(0, st - float(pad[0])), en + float(pad[-1])
        if en - st > 30: en = st + 30
        scenes.append((k, st, en, [(a, b, t) for a, b, t in L if a >= st - 0.1 and b <= en + 0.2]))
        notes.append(s.get("bracket_note")); modes.append((s.get("frame_mode"), s.get("crop_focus") or "auto_face"))
        note(stage="match", s1=sc1, s2=sc2, dur=round(en - st, 2))
    if not scenes: log("M:0"); raise RuntimeError("no scene matched")
    log(f"M:{len(scenes)}")
    S = sum(e - s for _, s, e, _ in scenes)
    if S > 48:
        f = 48 / S; scenes = [(k, s, s + (e - s) * f, c) for k, s, e, c in scenes]; S = 48
    fbd = (plan.get("flashback") or {}).get("duration_sec")
    total = max(30, min(60, S + (float(fbd) if fbd else 12))); M = total - S
    tempo, beats, song_len = beats_of(song)
    song_p = plan.get("song") or {}
    drop = float(song_p.get("beat_drop_sec") if song_p.get("beat_drop_sec") is not None else (cat_entry.get("beat_drop_sec") or 0))
    fb = plan.get("flashback") or {}
    if song_p.get("start_sec") is not None and fb.get("start_at") != "beat_drop":
        offset = float(song_p["start_sec"])
    else:
        offset = drop - S            # flashback starts exactly on the beat drop
    note(stage="music", drop=drop, offset=round(offset, 2))
    tl_beats = [b - offset for b in beats if S - 0.01 <= b - offset <= total]
    step = 1 if fb.get("style") == "fast_cuts" or tempo < 100 else 2
    grid = tl_beats[::step] if len(tl_beats) > 2 else [S + i * 1.0 for i in range(int(M) + 1)]
    if not grid or grid[0] > S + 0.3: grid = [S] + grid
    grid = [g for g in grid if g < total - 0.3] + [total]
    # montage source times
    moments = []
    for mm in (fb.get("moments") or plan.get("montage_moments") or []):
        k = key(mm.get("episode")); t = ts(mm["timestamp_or_dialogue"])
        if t is None or mm.get("dialogue"):
            if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan)
            ap = t
            _, r = find_line(subs[k], mm.get("dialogue") or mm["timestamp_or_dialogue"], *( (ap - 180, ap + 180) if ap is not None else (0.0, 1e9)))
            if r: t = subs[k][r[0]][0]
        if t is None:
            if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan)
            _, r = find_line(subs[k], mm["timestamp_or_dialogue"])
            if r: t = subs[k][r[0]][0]
        if t is not None: moments.append((k, t))
    if not moments:
        moments = [(k, s + (e - s) * 0.5) for k, s, e, _ in scenes]
    log(f"MM:{len(moments)}")
    grade = plan.get("grade") or (",eq=contrast=1.07:saturation=1.18:gamma=0.98,colorbalance=rs=0.04:bs=-0.05:rh=-0.03:bh=0.04" if "color_lut" in effects else "")
    if plan.get("frame_mode") == "vignette_rounded": grade += ",vignette=PI/6"
    segs = []; cap_events = []; words = []; tpos = 0.0; dlg_windows = []
    for i, (k, s, e, caps) in enumerate(scenes):
        p = os.path.join(WORK, f"s{i}.mp4"); cut(srcs[k], s, e - s, p, 1.0, grade); segs.append(p)
        if modes[i][0] == "zoom_crop": zc.append((p, tpos, tpos + e - s, modes[i][1]))
        ws = scene_words(p)
        if ws: words.extend({"t0": tpos + a, "t1": tpos + b, "word": w} for a, b, w in ws)
        else:
            for a, b, t in caps:
                tw = t.split(); stp = (b - a) / max(1, len(tw))
                words.extend({"t0": tpos + a - s + q * stp, "t1": tpos + a - s + (q + 1) * stp, "word": w} for q, w in enumerate(tw))
        dlg_windows.append((tpos, tpos + e - s)); tpos += e - s
    mon_start = tpos
    for j in range(len(grid) - 1):
        d = grid[j + 1] - grid[j]
        if d < 0.2: continue
        k, t = moments[j % len(moments)]
        t = t + (j // len(moments)) * 2.5
        ex = ""   # no desaturated/reverse flashback look
        p = os.path.join(WORK, f"m{j}.mp4"); cut(srcs[k], t, d, p, 0.12, grade + ex); segs.append(p)
        tpos += d
    total = tpos
    tl = os.path.join(WORK, "timeline.mp4"); assemble(segs, tl); log("C:ok")
    keep = {z[0] for z in zc}
    for s in segs:
        if s not in keep: os.remove(s)
    # --- stage A: 1080x1920 canvas
    fx = [b for b in tl_beats if mon_start <= b <= total]
    flash = "+".join(f"between(t,{b:.3f},{b + 0.07:.3f})" for b in fx[:80]) or "0"
    zoom = "+".join(f"between(it,{b:.3f},{b + 0.18:.3f})*(1-(it-{b:.3f})/0.18)" for b in fx[:80]) or "0"
    fgw = int(W * FG) // 2 * 2
    zen = "+".join(f"between(t,{b:.3f},{b + 0.13:.3f})" for b in fx[:80]) or "0"
    vf = (f"[0:v]split=3[a][b][z];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=24:2,drawbox=c=black@0.25:t=fill[bg];"
          f"[b]scale={fgw}:-2:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[c1];")
    if "zoom_on_beat" in effects and fx:
        # punch = full-width frame for ~130 ms on each beat (still fits the canvas -> nothing cut)
        vf += f"[z]scale={W}:-2:flags=lanczos[fz];[c1][fz]overlay=(W-w)/2:(H-h)/2:enable='{zen}'"
    else:
        vf += "[z]nullsink;[c1]null"
    vf += ",setsar=1"
    # no white beat flash (BiBi: no flashback/flash look)
    vf += f",fps={FPS},format=yuv420p[v]"
    canvas = os.path.join(WORK, "canvas.mp4")
    run(["ffmpeg", "-y", "-v", "error", "-i", tl, "-filter_complex", vf, "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", canvas])
    log("A:ok")
    for (clip, a, b, focus) in zc:          # face-safe zoom_crop: overlay a vertical crop over that window
        win = crop_window(clip, focus)
        if win is None:
            log("Z:fb"); note(stage="zoom_crop", fallback=True)
        else:
            cw, ch, x, y = win
            zp = os.path.join(WORK, "zc.mp4"); c2 = os.path.join(WORK, "canvas_z.mp4")
            run(["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf", f"crop={cw}:{ch}:{x}:{y},scale={W}:{H}:flags=lanczos,setsar=1,fps={FPS}",
                 "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", zp])
            run(["ffmpeg", "-y", "-v", "error", "-i", canvas, "-itsoffset", f"{a:.3f}", "-i", zp, "-filter_complex",
                 f"[0:v][1:v]overlay=0:0:eof_action=pass:enable='between(t,{a:.3f},{b - 0.02:.3f})',format=yuv420p[v]",
                 "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", c2])
            os.replace(c2, canvas); os.remove(zp); log("Z:ok"); note(stage="zoom_crop", win=win)
        os.remove(clip)
    hook = (plan.get("caption") or {}).get("hook_text", "")
    hook_in_ass = True
    if "text_behind_head" in effects and hook:
        try:
            c2 = os.path.join(WORK, "canvas2.mp4"); text_behind(canvas, c2, hook); os.replace(c2, canvas); hook_in_ass = False; log("T:ok")
        except Exception as e:
            note(stage="tbh", err=f"{type(e).__name__}: {str(e)[:200]}"); log("T:skip")
    # fg height in 4K
    _, sw, sh = probe(tl)
    fg_h4k = int(2 * fgw * sh / sw)
    cap = plan.get("caption") or {}
    ass = os.path.join(WORK, "caps.ass")
    fgh = int(fgw * sh / sw)
    lay = {"plate_x": (W - fgw) // 2, "plate_y": (H - fgh) // 2, "plate_w": fgw, "plate_h": fgh}
    sky_ok = False
    try:
        sys.path.insert(0, os.path.join(ROOT, "skycaps"))
        import dialogue_caps as DC
        from pathlib import Path
        hl = {norm(x) for x in cap.get("highlight_words", [])}
        for w in words:
            if norm(w["word"]) in hl: w["word"] = w["word"].upper()
        rr = DC.build(words, mon_start, lay, out_ass=Path(ass))
        sky_ok = bool(rr); log("CAP:sky" if sky_ok else "CAP:none")
    except Exception as e:
        note(stage="skycaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    if not sky_ok:
        make_ass(cap_events, "", cap.get("highlight_words", []), cap.get("style", "glow"), fg_h4k, ass, False); log("CAP:fb")
    hook_ass = os.path.join(WORK, "hook.ass")
    th = plan.get("top_hook")
    make_ass([], "" if th else hook, [], "glow", fg_h4k, hook_ass, hook_in_ass, float((plan.get("caption") or {}).get("hook_sec") or 3.2),
             [(a, b, n) for (a, b), n in zip(dlg_windows, notes) if n])
    # audio: dialogue windows -> music low, montage -> music high
    win = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in dlg_windows)
    mvol = f"if(gt({win},0),{dlg_lin:.4f},{mon_lin:.4f})"
    if offset >= 0:
        mus = f"[1:a]atrim=start={offset:.3f},asetpts=PTS-STARTPTS"
    else:
        ms = int(-offset * 1000); mus = f"[1:a]adelay={ms}|{ms},asetpts=PTS-STARTPTS"
    af = (f"{mus},aresample=48000,aformat=channel_layouts=stereo,volume='{mvol}':eval=frame,afade=t=in:d=0.4,afade=t=out:st={max(0, total - 1.2):.3f}:d=1.2[m];"
          f"[0:a]aresample=48000[d];[d][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
    extra_in = []; ov = ""
    if th and th.get("text"):
        try:
            import top_hook
            png, hx, hy, hh = top_hook.make(th["text"], th.get("style"), 3840 // 2 - fg_h4k // 2, os.path.join(WORK, "tophook.png"))
            d = th.get("duration"); en = "" if d in (None, "full_video") else f":enable='lte(t,{float(d):.2f})'"
            extra_in = ["-loop", "1", "-i", png]; ov = f"[vb][3:v]overlay={hx}:{hy}{en}:shortest=1,format=yuv420p[vout]"; log("TH:ok")
        except Exception as e:
            note(stage="top_hook", err=f"{type(e).__name__}: {str(e)[:200]}"); log("TH:x")
    sharp = float(plan.get("sharpen", 0.6))
    vf2 = (f"[2:v]scale=2160:3840:flags=lanczos,unsharp=5:5:{sharp:.2f}:5:5:0.0,ass={ass}:fontsdir=skycaps/remotion/public/fonts,ass={hook_ass}:fontsdir=fonts,fps={FPS},format=yuv420p" + ("[vb];" + ov if ov else "[vout]"))
    run(["ffmpeg", "-y", "-v", "error", "-i", tl, "-i", song, "-i", canvas, *extra_in, "-filter_complex", af + ";" + vf2,
         "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "fast", "-profile:v", "high", "-level", "5.2", "-b:v", "35M", "-maxrate", "40M", "-bufsize", "70M",
         "-g", "120", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", out_path])
    log("X:ok")
    os.remove(canvas); os.remove(tl)
    note(stage="render", total=round(total, 2), scenes=len(scenes), montage_cuts=len(grid) - 1, tempo=tempo)
    return total

async def tg_part(blob):
    from common import tg_client, channels
    from plan_tools import validate, add_history
    data = json.loads(dec_bytes(blob.encode()))
    plan = validate(data["plan"]); ids = data["vault_ids"]
    entry = {"beat_drop_sec": (plan.get("song") or {}).get("beat_drop_sec") or 0}
    song = os.path.join(WORK, "song.mp3")
    sp = plan.get("song") or {}
    env = {**os.environ, "PREFIX": "Skywalker"}
    sg = os.path.join(os.path.dirname(ROOT), "scripts", "tg_songs.py")
    r = subprocess.run([sys.executable, sg, "pick", song, str(sp.get("genre") or sp.get("mood") or ""), str(sp.get("name") or "")], env=env)
    if r.returncode != 0 or not os.path.exists(song):
        r = subprocess.run([sys.executable, sg, "pick", song, "", ""], env=env)
    if not os.path.exists(song): log("E:nosong"); raise RuntimeError("no song")
    c = await tg_client(); ch = await channels(c)
    srcs = {}; servers = []
    for k, mid in ids.items():
        m = await c.get_messages(ch["Raw_Media_Vault"], ids=int(mid))
        if os.environ.get("FULL_DL") == "1":
            p = os.path.join(WORK, f"src_{k}.bin"); import fastdl; await fastdl.fast_download(c, m, p); srcs[k] = p
        else:   # stream: only the seconds the plan needs are pulled from Telegram (no full movie download)
            import tgstream
            sv, port = await tgstream._serve(c, m, m.file.size); servers.append(sv)
            ext = os.path.splitext(getattr(m.file, "name", None) or "x.mkv")[1] or ".mkv"
            srcs[k] = f"http://127.0.0.1:{port}/src_{k}{ext}"
    log("P:v" if os.environ.get("FULL_DL") == "1" else "P:stream")
    out = "final.mp4"
    import build2
    try:   # build runs in a worker thread so this loop keeps serving Telegram byte ranges to ffmpeg
        total = await asyncio.to_thread(build2.build, srcs, song, plan, entry, out)
    finally:
        for sv in servers: sv.close()
        await c.disconnect()
        try:
            import tgstream; log(f"S:pulled {tgstream.STATS['bytes'] // 2**20}MB")
        except Exception: pass
    for p in srcs.values():
        if os.path.exists(p): os.remove(p)
    info, w, h = probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    note(stage="final", w=w, h=h, fps=v.get("r_frame_rate"), size=os.path.getsize(out), dur=info["format"].get("duration"))
    c = await tg_client(); ch = await channels(c)
    from telethon import types
    tag = "#" + os.urandom(4).hex()
    cap_txt = tag
    pm = plan.get("publish_meta") or {}
    if pm:
        parts = [pm.get("title") or "", pm.get("description") or "",
                 " ".join(("#" + h.lstrip("#")) for h in (pm.get("hashtags") or [])), pm.get("credits") or ""]
        cr = pm.get("credits")
        parts[3] = " | ".join(str(v) for v in cr.values() if v) if isinstance(cr, dict) else (cr or "")
        cap_txt = "\n\n".join(x.strip() for x in parts if x and x.strip())
        if len(cap_txt) > 1024:
            cut_at = cap_txt.rfind(" ", 0, 1021); cap_txt = cap_txt[:cut_at if cut_at > 800 else 1021].rstrip() + "…"
    await c.send_file(ch["Final_4K_Outputs"], out, caption=cap_txt, supports_streaming=True,
                      attributes=[types.DocumentAttributeVideo(duration=int(total), w=w, h=h, supports_streaming=True)])
    await c.disconnect(); log("U:ok")
    hist = load_enc("data/history.enc", {})
    save_enc("data/history.enc", add_history(plan, hist))
    if data.get("artifact"):
        open("final.enc", "wb").write(enc_bytes(open(out, "rb").read())); log("AR:ok")
    if os.path.exists("contact.png"):
        open("contact.enc", "wb").write(enc_bytes(open("contact.png", "rb").read())); os.remove("contact.png")
    return 0

if __name__ == "__main__":
    try:
        rc = asyncio.run(tg_part(os.environ["RENDER_BLOB"]))
    except Exception as e:
        note(stage="render", error=f"{type(e).__name__}: {str(e)[:400]}"); log(f"E:render:{type(e).__name__}"); rc = 1
        import traceback; tb = traceback.extract_tb(e.__traceback__); log("E:at:" + ",".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in tb[-4:]))
    write_report("report_render.enc"); sys.exit(rc)
