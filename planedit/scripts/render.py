"""Render the daily vertical 4K short. Never crops the movie frame (fit + blurred background)."""
import os, sys, re, json, math, glob, asyncio, random, subprocess
sys.path.insert(0, os.path.dirname(__file__))
from common import log, note, run, norm, load_enc, save_enc, enc_bytes, dec_bytes, write_report, ROOT, is_language_free

any_lang = is_language_free

W, H, FPS = 1080, 1920, 60          # work canvas; final = 2x
FG = 0.94                           # movie width share (zoom max 1.06 -> never cut)
WORK = "work"; os.makedirs(WORK, exist_ok=True)

def probe(p):
    j = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p]))
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    return j, int(v["width"]), int(v["height"])

class HardsubSourceError(RuntimeError):
    """Raised when a source file carries burned-in (hardcoded) subtitles."""


class NoEnglishAudioError(RuntimeError):
    """Raised when no audio track in a dialogue-edit source has verified spoken English."""

MIN_FINAL_SEC = 25.0   # BiBi Dec 20: every edit is at least 25 s long; shorter renders fail QA and are never uploaded


class FinalQAFailError(RuntimeError):
    """Raised when the final rendered MP4 fails pre-Telegram auto-QA."""

_AMAP_CACHE = {}
_AMAP_VERIFIED_CACHE = {}
_LANG_WM = None

def audio_sample_spots(duration, sample_sec=14.0):
    """Pick 2-3 timestamps safely past the intro (never in the first 10 s).
    Episodes/anime (< 45 min): ~3 min, ~40%, ~65%. Movies/long series (>= 45 min): ~8 min, ~35%, ~60%."""
    dur = float(duration or 0.0)
    if dur <= 26.0:
        t0 = max(11.0, min(max(11.0, dur - 5.0), dur * 0.45)) if dur > 15.0 else max(11.0, dur * 0.5)
        return [round(t0, 1)]
    hi = max(11.0, dur - float(sample_sec) - 2.0)
    if dur < 2700.0:
        raw = [180.0, dur * 0.40, dur * 0.65]
    else:
        raw = [480.0, dur * 0.35, dur * 0.60]
    spots = []
    for t in raw:
        tc = round(min(max(11.0, t), hi), 1)
        if all(abs(tc - s) >= 15.0 for s in spots):
            spots.append(tc)
    if not spots:
        spots = [round(min(max(11.0, dur * 0.4), hi), 1)]
    return sorted(spots)

def _audio_stream_rank(st):
    """Order candidate audio tracks: clean tagged English -> untagged -> English commentary -> other."""
    tags = {k.lower(): str(v).lower() for k, v in (st.get("tags") or {}).items()}
    lang = tags.get("language", "").strip()
    title = tags.get("title", "").strip()
    disp = st.get("disposition") or {}
    is_eng = lang in ("eng", "en", "english") or bool(re.search(r"\beng(?:lish)?\b", title, re.I))
    is_untagged = (lang in ("", "und")) and not is_eng
    bad_t = any(w in title for w in ("commentary", "descriptive", "director", "audio description")) or bool(disp.get("comment") or disp.get("descriptions"))
    if is_eng and not bad_t:
        tier = 3
    elif is_untagged and not bad_t:
        tier = 2
    elif is_eng:
        tier = 1
    else:
        tier = 0
    return (tier, -int(st.get("index", 0)))

def _default_lang_detector(arr):
    """Lightweight language detector on 16 kHz mono float32 audio via faster-whisper tiny."""
    global _LANG_WM
    from faster_whisper import WhisperModel
    if _LANG_WM is None:
        _LANG_WM = WhisperModel("tiny", device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    segs, info = _LANG_WM.transcribe(arr, language=None, vad_filter=True, beam_size=1)
    # Consume at most 2 segments to confirm speech exists without wasting CPU
    has_speech = False
    for i, s in enumerate(segs):
        if (s.text or "").strip():
            has_speech = True
        if i >= 1:
            break
    lang = (getattr(info, "language", None) or "").lower()
    prob = float(getattr(info, "language_probability", 0.0) or 0.0)
    return lang, prob, has_speech

def _detect_stream_lang(src, stream_map, duration, sample_sec=14.0, detector=None):
    """Sample 2-3 mid-file spots (skipping intro) on one audio stream; early-exit once spoken English is confirmed."""
    import numpy as np
    detect_fn = detector or _default_lang_detector
    spots = audio_sample_spots(duration, sample_sec=sample_sec)
    best = (None, 0.0, None)
    for t in spots:
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{t:.1f}", "-i", src, "-map", stream_map,
             "-t", f"{sample_sec:.1f}", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
            capture_output=True, timeout=60
        )
        raw = r.stdout or b""
        if len(raw) < 16000 * 4:
            continue
        arr = np.frombuffer(raw[: (len(raw) // 4) * 4], np.float32)
        rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) else 0.0
        if rms < 0.003:
            continue
        lang, prob, has_speech = detect_fn(arr)
        if lang == "en" and prob >= 0.60 and (has_speech or prob >= 0.75):
            return ("en", prob, t)
        if lang and prob > best[1]:
            best = (lang, prob, t)
    return best

def verify_english_audio(p, require_english=True, info=None, detector=None):
    """Verify & select the spoken-English audio track (skipping intro via multi-spot check).
    Caches per file. Raises NoEnglishAudioError if require_english=True and no track speaks English."""
    cache_key = (p, bool(require_english))
    if detector is None and cache_key in _AMAP_VERIFIED_CACHE:
        res = _AMAP_VERIFIED_CACHE[cache_key]
        if res is None:
            raise NoEnglishAudioError("no English audio detected")
        return res
    try:
        j = info if (isinstance(info, dict) and info.get("streams")) else json.loads(
            run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p])
        )
        ast = [s for s in (j.get("streams") or []) if s.get("codec_type") == "audio"]
        dur = float((j.get("format") or {}).get("duration") or 0.0)
    except Exception:
        ast, dur = [], 0.0
    if not ast:
        if require_english:
            log("A:noeng")
            raise NoEnglishAudioError("no audio streams")
        _AMAP_CACHE[p] = "0:a:0"
        return "0:a:0"
    ranked = sorted(ast, key=_audio_stream_rank, reverse=True)
    if not require_english:
        best_map = f"0:{ranked[0]['index']}"
        _AMAP_CACHE[p] = best_map
        if detector is None:
            _AMAP_VERIFIED_CACHE[cache_key] = best_map
        return best_map
    probe_failed = False
    for st in ranked[:4]:
        smap = f"0:{st['index']}"
        try:
            lang, prob, spot = _detect_stream_lang(p, smap, dur, detector=detector)
        except Exception as e:
            probe_failed = True
            note(stage="audio_verify", err=f"{type(e).__name__}: {str(e)[:160]}")
            continue
        if lang == "en" and prob >= 0.60:
            _AMAP_CACHE[p] = smap
            if detector is None:
                _AMAP_VERIFIED_CACHE[cache_key] = smap
            log("A:eng")
            note(stage="audio_verify", ok=True, track=st["index"], lang=lang, prob=round(prob, 2), spot=spot)
            return smap
    # If Whisper itself errored out, trust an explicit non-commentary English tag rather than crashing
    if probe_failed and _audio_stream_rank(ranked[0])[0] == 3:
        smap = f"0:{ranked[0]['index']}"
        _AMAP_CACHE[p] = smap
        if detector is None:
            _AMAP_VERIFIED_CACHE[cache_key] = smap
        log("A:tag")
        return smap
    if detector is None:
        _AMAP_VERIFIED_CACHE[cache_key] = None
    log("A:noeng")
    note(stage="audio_verify", ok=False, tracks=len(ast))
    raise NoEnglishAudioError("no English audio detected")

def jpn_esub_audio_map(p, info=None, plan=None, detector=None):
    """BiBi Dec 21: anime source with NO English audio -> '0:<idx>' of its Japanese audio track when the file also
    carries an English soft (text) subtitle track; else None. Hindi or any other track is never returned.
    Untagged tracks are identified by spoken-language detection ('ja')."""
    from common import is_anime, jpn_esub_tracks, english_soft_sub_streams, audio_is_english
    if plan is not None and not is_anime(plan):
        return None
    try:
        j = info if (isinstance(info, dict) and info.get("streams")) else json.loads(
            run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", p]))
    except Exception:
        return None
    ss = j.get("streams") or []
    hit = jpn_esub_tracks(ss)
    if hit is None and english_soft_sub_streams(ss):
        auds = [s for s in ss if s.get("codec_type") == "audio"]
        if auds and not any(audio_is_english(s) for s in auds):
            dur = float((j.get("format") or {}).get("duration") or 0.0)
            for st in auds:
                lang_t = str((st.get("tags") or {}).get("language", "")).strip().lower()
                if lang_t not in ("", "und"):
                    continue                     # tagged Hindi / other language: never used
                try:
                    lang, prob, _spot = _detect_stream_lang(p, f"0:{st['index']}", dur, detector=detector)
                except Exception:
                    continue
                if lang == "ja" and prob >= 0.60:
                    hit = (int(st["index"]), -1); break
    if hit is None:
        return None
    smap = f"0:{hit[0]}"
    _AMAP_CACHE[p] = smap                        # every later cut / pcm / vocals uses the Japanese track
    log("A:jpnesub")
    note(stage="audio_verify", ok=True, track=hit[0], lang="ja", esub=True)
    return smap

def eng_audio_map(p, require_english=False):
    """Pick English audio stream (returns verified spoken-English track when cached), else best tagged or 0:a:0."""
    if require_english:
        return verify_english_audio(p, require_english=True)
    if p in _AMAP_CACHE: return _AMAP_CACHE[p]
    try:
        j = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-select_streams", "a", "-of", "json", p]))
        ast = j.get("streams") or []
        if ast:
            best = max(ast, key=_audio_stream_rank)
            if _audio_stream_rank(best)[0] >= 1:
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
TEXT_SUB_CODECS = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
SUB_SIGNS_RE = re.compile(r"\b(signs?|songs?|forced|commentary|lyrics?|titles?)\b", re.I)
SUB_SDH_RE = re.compile(r"\b(sdh|hearing|cc|closed\s*captions?)\b", re.I)

def rank_sub_streams(streams):
    """Rank embedded text subtitle tracks: clean full English dialogue first, SDH second, signs/songs/forced last."""
    subs = [s for s in (streams or []) if s.get("codec_type") == "subtitle" and s.get("codec_name") in TEXT_SUB_CODECS]
    subs = [s for s in subs if ((s.get("tags") or {}).get("language", "").lower() in ("eng", "en", "english", "", "und"))]
    def _key(s):
        tags = s.get("tags") or {}
        lang = str(tags.get("language", "")).lower()
        title = str(tags.get("title", "")).lower()
        disp = s.get("disposition") or {}
        is_signs = bool(SUB_SIGNS_RE.search(title)) or bool(disp.get("forced")) or bool(disp.get("comment"))
        is_sdh = bool(SUB_SDH_RE.search(title)) or bool(disp.get("hearing_impaired"))
        cat = 2 if is_signs else (1 if is_sdh else 0)
        lang_r = 0 if lang in ("eng", "en", "english") else 1
        return (cat, lang_r, int(s.get("index", 0)))
    subs.sort(key=_key)
    return subs

def _parse_srt_file(path):
    """Pure-Python SRT parser fallback when pysubs2 is not installed."""
    raw = open(path, "r", encoding="utf-8", errors="ignore").read()
    lines = []
    for blk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        ls = [x.strip() for x in blk.splitlines() if x.strip()]
        if len(ls) < 2: continue
        tm = next((x for x in ls if "-->" in x), None)
        if not tm: continue
        parts = tm.split("-->")
        a, b = ts(parts[0].strip()), ts(parts[1].strip().split()[0])
        if a is None or b is None: continue
        idx_t = ls.index(tm)
        txt = " ".join(ls[idx_t + 1:])
        txt = re.sub(r"\{[^}]*\}|<[^>]+>", "", txt).replace("\\N", " ").strip()
        if txt: lines.append((a, b, txt))
    return lines

def _extract_sub_lines(src, track_idx, out):
    run(["ffmpeg", "-y", "-v", "error", "-i", src, "-map", f"0:{track_idx}", out])
    try:
        import pysubs2
        ev = pysubs2.load(out)
        lines = []
        for e in ev:
            t = re.sub(r"\{[^}]*\}|<[^>]+>", "", e.text).replace("\\N", " ").strip()
            if t: lines.append((e.start / 1000, e.end / 1000, t))
        return lines
    except ModuleNotFoundError:
        return _parse_srt_file(out)

SUB_ORIGIN = {}   # BiBi Dec 20: src -> embedded | opensubtitles | public_srt | whisper | none (only real subtitles give caption words)
REAL_SUB_ORIGINS = ("embedded", "opensubtitles", "public_srt")

def get_subs(src, info, plan, k=None, allow_whisper=True, embedded_stream=False, embedded_only=False):
    """priority: full-dialogue embedded text track (skipping signs/songs/forced) -> OpenSubtitles -> whisper (full files only).
    BiBi Dec 21: embedded_stream reads the embedded English track also from a streamed source, embedded_only returns
    only the file's own embedded subtitle (anime with Japanese audio: the subtitle must belong to this exact file)."""
    stream = str(src).startswith("http")
    subs = rank_sub_streams(info.get("streams") or [])
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    min_cues = 30 if (dur == 0.0 or dur >= 600.0) else 5
    out = os.path.join(WORK, "subs.srt")
    best_fallback = []
    if subs and (not stream or embedded_stream):
        for i, st in enumerate(subs):
            try:
                lines = _extract_sub_lines(src, st["index"], out)
            except Exception as e:
                log(f"S:emb:w:{type(e).__name__}")
                continue
            if len(lines) >= min_cues:
                log("S:emb")
                note(stage="subs", n=len(lines), src="embedded", track=st["index"])
                SUB_ORIGIN[src] = "embedded"
                return lines
            if len(lines) > len(best_fallback):
                best_fallback = lines
            if i + 1 < len(subs):
                log("S:skip_signs")
    if embedded_only:
        SUB_ORIGIN[src] = "embedded" if best_fallback else "none"
        if best_fallback: log("S:emb")
        return best_fallback
    try:
        import opensubtitles as OS
        L = OS.fetch_subs(plan, k)
        if L:
            SUB_ORIGIN[src] = "opensubtitles"
            return L
    except Exception as e:
        log(f"OS:w:{type(e).__name__}")
    try:     # BiBi Dec 21 layer 3: free public English .srt (no key) when the file has none and the API keys gave nothing
        import public_subs as PS
        L = PS.fetch_public(plan, k)
        if L:
            note(stage="subs", n=len(L), src="public_srt")
            SUB_ORIGIN[src] = "public_srt"
            return L
    except Exception as e:
        log(f"PS:w:{type(e).__name__}")
    if stream:   # streaming: embedded subs would need the whole file -> scenes are found by whisper on the plan windows
        SUB_ORIGIN[src] = "none"; log("S:stream"); return []
    if best_fallback:
        log("S:emb")
        note(stage="subs", n=len(best_fallback), src="embedded_fb")
        SUB_ORIGIN[src] = "embedded"
        return best_fallback
    if not allow_whisper:
        SUB_ORIGIN[src] = "none"; return []
    SUB_ORIGIN[src] = "whisper"
    import pysubs2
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
def song_file_banned(path):
    """True if a local mp3 is a permanently banned song (config/music_denylist.json)."""
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "scripts"))
        import tg_songs as TS
        return TS.is_banned(os.path.basename(path))
    except Exception:
        return False

def build2_longer_local_song(need_sec, avoid=None):
    """longest track in the repo music/ folder that lasts at least need_sec, or None."""
    md = os.path.join(os.path.dirname(ROOT), "music")
    best = None
    for f in sorted(glob.glob(os.path.join(md, "*.mp3")) + glob.glob(os.path.join(md, "lib", "*.mp3"))):
        if avoid and os.path.abspath(f) == os.path.abspath(avoid): continue
        if song_file_banned(f): continue
        try:
            d = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                               "default=nk=1:nw=1", f], text=True, timeout=30).strip())
        except Exception:
            continue
        if d >= need_sec and (best is None or d > best[0]): best = (d, f)
    return None if best is None else best[1]

def local_fallback_song(mood, out):
    """last resort when Telegram has no usable song: best hard-beat track of the repo's own music/ folder."""
    try:
        import shutil
        sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "scripts"))
        import tg_songs as TS
        md = os.path.join(os.path.dirname(ROOT), "music")
        lib = json.load(open(os.path.join(md, "library.json"))).get("tracks") or []
        have = [(t_, os.path.join(md, t_.get("file") or "")) for t_ in lib if t_.get("file")]
        have += [(t_, os.path.join(md, "lib", t_.get("file") or "")) for t_ in lib if t_.get("file")]
        have = [(t_, f) for t_, f in have if os.path.isfile(f) and not song_file_banned(f) and not TS.is_banned(" ".join(str(t_.get(k) or "") for k in ("file", "artist", "title", "credit")))]
        caps = [" ".join(str(t_.get(k) or "") for k in ("title", "genre")) for t_, _ in have]
        i = TS.fallback_index(caps, mood)
        if i is None: return None
        shutil.copyfile(have[i][1], out); log("SONG:local")
        return out
    except Exception as e:
        log(f"SONG:local:x:{type(e).__name__}"); return None

def build(srcs, song, plan, cat_entry, out_path):
    audio = plan.get("audio") or {}
    dlg_lin = 10 ** (audio.get("dialogue_db", -18) / 20); mon_lin = 10 ** (audio.get("montage_db", -3) / 20)
    effects = set(plan.get("effects") or [])
    infos = {}; subs = {}
    for k, p in srcs.items():
        info, w, h = probe(p)
        if not (h >= 700 or w >= 1200):
            log("Q:low"); raise RuntimeError(f"low res {w}x{h}")
        infos[k] = (info, w, h)
    log("Q:ok")
    def key(ep): return str(ep) if (ep is not None and str(ep) in srcs) else ("main" if "main" in srcs else next(iter(srcs)))
    # scenes
    scenes = []; notes = []; modes = []; zc = []
    for s in sorted(plan["scenes"], key=lambda s: s["order"]):
        k = key(s.get("episode"))
        if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan, k)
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
            if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan, k)
            ap = t
            _, r = find_line(subs[k], mm.get("dialogue") or mm["timestamp_or_dialogue"], *( (ap - 180, ap + 180) if ap is not None else (0.0, 1e9)))
            if r: t = subs[k][r[0]][0]
        if t is None:
            if k not in subs: subs[k] = get_subs(srcs[k], infos[k][0], plan, k)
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

def final_qa_check(out_path, plan, qa_dict=None, info=None):
    """Pre-Telegram final auto-QA gate: valid streams, sane resolution/duration, non-silent audio, caption/dialogue integrity."""
    def _fail(reason):
        log(f"QA:fail:{reason}")
        note(stage="final_qa", ok=False, reason=reason)
        raise FinalQAFailError(f"final qa failed: {reason}")

    if not os.path.exists(out_path) or os.path.getsize(out_path) < 100 * 1024:
        _fail("corrupt")
    try:
        j = info if (isinstance(info, dict) and info.get("streams")) else json.loads(
            run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", out_path])
        )
    except Exception:
        _fail("corrupt")
    streams = j.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v or not a:
        _fail("nostream")
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    if w < 720 or h < 1280:
        _fail("res")
    dur = float((j.get("format") or {}).get("duration") or 0.0)
    _exact = bool((plan or {}).get("exact_cuts"))   # exact same-as-reference copies may be as long as the reference
    if dur < MIN_FINAL_SEC or dur > (180.0 if _exact else 95.0):   # BiBi Dec 20: never shorter than 25 s
        _fail("dur")
    if dur < 15.0 or dur > 75.0:
        log("QA:warn:dur")
    # Check audio is not silent via ffmpeg volumedetect
    try:
        vd = subprocess.run(
            ["ffmpeg", "-v", "info", "-i", out_path, "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120
        )
        txt = (vd.stderr or "") + "\n" + (vd.stdout or "")
        m_mean = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", txt)
        m_max = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", txt)
        mean_db = float(m_mean.group(1)) if m_mean else None
        max_db = float(m_max.group(1)) if m_max else None
        if (mean_db is not None and mean_db < -45.0) or (max_db is not None and max_db < -30.0):
            _fail("silent")
    except FinalQAFailError:
        raise
    except Exception as e:
        note(stage="final_qa", vol_err=type(e).__name__)
    # Dialogue & caption integrity checks for dialogue edits
    music_only = is_language_free(plan or {})
    if not music_only and isinstance(qa_dict, dict):
        blocks = qa_dict.get("blocks") or []
        if blocks and not any(b.get("status") != "FAILED" for b in blocks):
            _fail("nodlg")
        if int(qa_dict.get("caption_repeat_count") or 0) > 0:
            _fail("caprep")
        if qa_dict.get("caption_missing"):
            _fail("capmissing")
        # Dialogue voice must be audible: per-block source voice level and the mixed dialogue level
        aud = qa_dict.get("audio") or {}
        for key_ in ("vox_dialogue_rms_db", "dialogue_rms_db"):
            v_ = aud.get(key_)
            if v_ is not None and float(v_) < -45.0:
                _fail("voxmute")
        for r_ in aud.get("vox_blocks") or []:
            if r_.get("vox_rms_db") is not None and float(r_["vox_rms_db"]) < -45.0:
                _fail("voxmute")
    # Montage credits are replaced in build2 via Gemini pre-join & post-render repair; record telemetry without cancelling the edit.
    if isinstance(qa_dict, dict) and qa_dict.get("montage_span"):
        try:
            import build2 as _b2
            _sp = qa_dict.get("montage_span")
            _box = (qa_dict.get("layout") or {}).get("box")
            _n = _b2.montage_credits_in_render(out_path, _sp[0], _sp[1], _box)
        except Exception as e:
            _n = None; note(stage="final_qa", montage_err=type(e).__name__)
        if _n:
            log("QA:warn:montagecredits")
        note(stage="final_qa", montage_credit_frames=_n, final_vision_qa=qa_dict.get("final_vision_qa"))
    log("QA:ok")
    note(stage="final_qa", ok=True, dur=round(dur, 2), w=w, h=h)
    return True

async def tg_part(blob):
    from common import tg_client, channels
    from plan_tools import validate, add_history
    data = json.loads(dec_bytes(blob.encode()))
    plan = validate(data["plan"]); ids = data.get("vault_ids") or {}; local_srcs = data.get("local_srcs") or {}
    if data.get("yt_fallback"):
        plan["_short_clip"] = True
    try: json.dump(list(ids.values()), open("fail_src_ids.json", "w"))
    except Exception: pass
    # Skywalker: the song comes from Skywalker's own "Skywalker Songs" Telegram group (exact title first, then genre)
    sp = plan.get("song") or {}
    entry = {"beat_drop_sec": sp.get("beat_drop_sec") or 0}
    song = os.path.join(WORK, "song.mp3")
    os.makedirs(WORK, exist_ok=True)
    env = {**os.environ, "PREFIX": "Skywalker"}
    sg = os.path.join(os.path.dirname(ROOT), "scripts", "tg_songs.py")
    rq = subprocess.run([sys.executable, sg, "pick", song, str(sp.get("genre") or sp.get("mood") or ""), str(sp.get("name") or "")],
                        env=env, capture_output=True, text=True)
    print(rq.stdout, end="", flush=True)
    song_fb = "SG:fallback" in (rq.stdout or "")
    if rq.returncode != 0 or not os.path.exists(song):
        # BiBi Dec 21: never fail on a missing song -> any hard-beat song (local catalog last)
        rq = subprocess.run([sys.executable, sg, "pick", song, str(sp.get("mood") or "hype"), ""], env=env, capture_output=True, text=True)
        print(rq.stdout, end="", flush=True)
        song_fb = True
        if not os.path.exists(song):
            lp = local_fallback_song(sp.get("mood") or "", song)
            if lp: song_fb = True
    if not os.path.exists(song): log("E:song"); raise RuntimeError("song not found")
    try:   # a short clip cannot cover the edit -> use a full-length local track instead of looping the short one
        _sd = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                             "default=nk=1:nw=1", song], text=True, timeout=30).strip())
    except Exception:
        _sd = 0.0
    if 0 < _sd < 70.0:
        _lp = build2_longer_local_song(70.0, song)
        if _lp:
            import shutil; shutil.copyfile(_lp, song); song_fb = True
            log("SONG:short->full"); note(stage="song", short_song_replaced=True)
    if song_fb:
        log("SONG:fallback"); note(stage="song", fallback=True)
        plan["_song_fallback"] = True
        entry["beat_drop_sec"] = 0; sp["beat_drop_sec"] = None     # the plan's drop second belongs to the missing song
    log("P:s")
    c = None; ch = {}
    srcs = {}; servers = []; src_fps = {}; src_names = {}
    for k, lp in local_srcs.items():
        srcs[k] = lp
        src_names[k] = os.path.basename(str(lp))
    if ids:
        c = await tg_client(); ch = await channels(c)
    for k, mid in ids.items():
        m = await c.get_messages(ch["Raw_Media_Vault"], ids=int(mid))
        try: src_names[k] = (getattr(m.file, "name", "") or "") + " " + ((m.message or "")[:200])
        except Exception: src_names[k] = ""
        try:
            import hashlib
            doc_id = getattr(getattr(m, "document", None), "id", "") or ""
            src_fps[k] = hashlib.sha1(f"{int(mid)}|{m.file.size}|{doc_id}|{getattr(m.file, 'name', '') or ''}".encode()).hexdigest()[:20]
        except Exception:
            pass
        if os.environ.get("FULL_DL") == "1":
            p = os.path.join(WORK, f"src_{k}.bin"); import fastdl; await fastdl.fast_download(c, m, p); srcs[k] = p
        else:   # stream: only the seconds the plan needs are pulled from Telegram (no full movie download)
            import tgstream
            sv, port = await tgstream._serve(c, m, m.file.size); servers.append(sv)
            ext = os.path.splitext(getattr(m.file, "name", None) or "x.mkv")[1] or ".mkv"
            srcs[k] = f"http://127.0.0.1:{port}/src_{k}{ext}"
    log("P:v" if os.environ.get("FULL_DL") == "1" else "P:stream")
    # BiBi Dec 21: never render a source with burned-in (hardcoded) subtitles. Name / caption, container metadata and
    # (vision) the real bottom of the frames are checked BEFORE the build; a hit fails with code 'hsub' so the queue
    # skips this file and fetches the next candidate. Any check error never blocks the render.
    import hardsub as HS
    for k in list(dict.fromkeys([*ids.keys(), *local_srcs.keys()])):
        why = None
        try:
            nm = src_names.get(k) or ""
        except Exception:
            nm = ""
        try:
            if HS.filename_has_hardsub(nm): why = "name"
            elif await asyncio.to_thread(HS.metadata_has_hardsub, srcs[k]): why = "meta"
            elif await asyncio.to_thread(HS.has_burned_in_subtitles, srcs[k]): why = "vision"
            else:
                import source_qc as SQ
                ok_pic, why_pic = await asyncio.to_thread(SQ.check_source, srcs[k], nm)
                if not ok_pic:
                    why = why_pic or "hardsub"
        except Exception as e:
            log(f"HSUB:x:{type(e).__name__}"); why = "unread"
        if why:
            log(f"HSUB:reject:{why}"); note(stage="source", hardsub=why)
            raise HardsubSourceError("hardsub source")
    import build2, vault_cache as VC
    build2.CACHE_IN.clear(); build2.CACHE_OUT.clear()
    build2.SRC_FP.clear()
    for k, p_ in srcs.items():
        if k in src_fps: build2.SRC_FP[p_] = src_fps[k]
    if c is not None and ids:
        try:
            build2.CACHE_IN.update(await asyncio.wait_for(VC.load(c, plan, list(ids.keys())), 90))
        except Exception as e:
            log(f"VC:w:load:{type(e).__name__}")
    out = "final.mp4"
    try:   # build runs in a worker thread so this loop keeps serving Telegram byte ranges to ffmpeg
        total = await asyncio.to_thread(build2.build, srcs, song, plan, entry, out)
    finally:
        for sv in servers: sv.close()
        if c is not None: await c.disconnect()
        try:
            import tgstream; log(f"S:pulled {tgstream.STATS['bytes'] // 2**20}MB")
        except Exception: pass
    for p in srcs.values():
        if os.path.exists(p): os.remove(p)
    info, w, h = probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    note(stage="final", w=w, h=h, fps=v.get("r_frame_rate"), size=os.path.getsize(out), dur=info["format"].get("duration"))
    final_qa_check(out, plan, getattr(build2, "QA", None), info=info)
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
    if os.environ.get("NO_PUBLISH") == "1":
        log("U:skip")
    else:
        if "Final_4K_Outputs" not in ch:
            log("E:nochan"); raise RuntimeError("output channel missing")
        vm = await c.send_file(ch["Final_4K_Outputs"], out, caption=cap_txt, supports_streaming=True,
                               attributes=[types.DocumentAttributeVideo(duration=int(total), w=w, h=h, supports_streaming=True)])
        log("U:ok")
    # BiBi Dec 18: no custom thumbnail and no separate cover message -> only the video (with its caption) goes to Final_4K_Outputs
    try:
        saves = {k: VC.merge(build2.CACHE_IN.get(k), v) for k, v in build2.CACHE_OUT.items()}
        for k, v in saves.items(): v["duration"] = None
        await asyncio.wait_for(VC.save(c, plan, saves), 120)
    except Exception as e:
        log(f"VC:w:save:{type(e).__name__}")
    await c.disconnect()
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
        note(stage="render", error=f"{type(e).__name__}: {str(e)[:400]}"); log("E:render"); rc = 1
        em = str(e).lower()
        code = ("noeng" if (isinstance(e, NoEnglishAudioError) or "no english audio" in em) else
                "qa" if (isinstance(e, FinalQAFailError) or "final qa failed" in em) else
                "dlg" if ("planned dialogue not found" in em or "no block verified" in em or "planned dialogue voice muted" in em) else
                "hsub" if (isinstance(e, HardsubSourceError) or "hardsub source" in em) else
                "credits" if "credits/intro/trailer footage remains" in em else
                "timeout" if (isinstance(e, subprocess.TimeoutExpired) or "timeoutexpired" in em or "timed out" in em) else
                "lowres" if "low res" in em else "song" if "song not found" in em else "render")
        try: open("fail_code.txt", "w").write(code)        # local only: plan_queue turns it into a private note
        except OSError: pass
    write_report("report_render.enc"); sys.exit(rc)
