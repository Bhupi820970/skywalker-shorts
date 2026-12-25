"""v3 render core: fixed video box + hook box on top, face-safe moderate crop, whisper-verified clips,
subtitle-text captions timed by whisper words, ducked music, QA. Plans are data only."""
import os, re, json, glob, subprocess, statistics, difflib
import numpy as np
from common import log, note, run, norm, ROOT
import render as R

CW, CH, FPS = 2160, 3840, 60
WORK = R.WORK
SR = 48000
YUNET = os.path.join(ROOT, "models", "face_detection_yunet_2023mar.onnx")
QA = {"blocks": [], "sync": [], "faces": {}, "layout": {}, "audio": {}}
CACHE_IN, CACHE_OUT = {}, {}     # Edit_Data_Vault: {src_key: {"subs", "blocks", "shots"}} (render.py loads/saves, fail-safe)
def _co(k): return CACHE_OUT.setdefault(k, {"subs": [], "blocks": {}, "shots": []})

# ---------------- colour grade ----------------
# BiBi Dec 17: default movie grade = Grade 3 "Cool Steel Cinema" (key "punchy_cinematic" kept for old plans).
GRADES = {
    # BiBi Dec 17 (Gladiator fix): old punchy preset crushed blacks (1.6% -> 20.9% dark px) and pushed highlights
    # yellow/orange -> replaced by the user-picked Grade 3 "Cool Steel Cinema" (clean, slightly cool, no crushed blacks)
    "punchy_cinematic": ",eq=contrast=1.07:saturation=1.03:gamma=1.02,colorbalance=rs=-0.03:bs=0.04:rm=-0.015:bm=0.02:rh=0.0:bh=0.01",
    "cool_steel_cinema": ",eq=contrast=1.07:saturation=1.03:gamma=1.02,colorbalance=rs=-0.03:bs=0.04:rm=-0.015:bm=0.02:rh=0.0:bh=0.01",
    "dark_teal_gold":   ",eq=contrast=1.15:saturation=1.10:gamma=0.95,curves=master='0/0 0.08/0.04 0.5/0.49 0.93/0.95 1/0.98',"
                        "colorbalance=rs=-0.08:bs=0.09:rh=0.09:gh=0.03:bh=-0.09,vibrance=intensity=0.12",
    "icy_blue_dark":    ",eq=contrast=1.12:saturation=1.0:gamma=0.95,colorbalance=rs=-0.05:bs=0.09:rm=-0.03:bm=0.05,vibrance=intensity=0.10",
    "anime_vibrant_sharp": ",eq=contrast=1.08:saturation=1.30,vibrance=intensity=0.20",
    "hdr_gaming":       ",eq=contrast=1.12:saturation=1.22:gamma=0.98,vibrance=intensity=0.22",
    "natural_clean":    ",eq=contrast=1.06:saturation=1.06,vibrance=intensity=0.08",
    "muted_minimal":    ",eq=contrast=1.04:saturation=0.92",
    # BiBi Dec 17 YT refs: Weathering-style rainy teal look (cyan cast, cool mids, soft bloom) and Firefly-Wedding night
    # look (deep blue shadows/mids, crushed blacks, saturated crimson that survives the blue cast)
    "weathering_teal_glow": ",eq=contrast=1.10:saturation=1.22:gamma=0.98,curves=master='0/0.02 0.08/0.06 0.5/0.5 0.92/0.95 1/0.985',"
                        "colorbalance=rs=-0.10:gs=0.02:bs=0.09:rm=-0.07:gm=0.02:bm=0.05:rh=-0.02:gh=0.01:bh=0.03,vibrance=intensity=0.14,"
                        "split[gw0][gw1];[gw1]gblur=sigma=14,eq=brightness=-0.06:contrast=1.2[gw2];[gw0][gw2]blend=all_mode=screen:all_opacity=0.16",
    "night_blue_crimson": ",eq=contrast=1.16:saturation=1.20:gamma=0.94,curves=master='0/0 0.10/0.04 0.5/0.47 0.92/0.95 1/0.99',"
                        "colorbalance=rs=-0.05:gs=-0.03:bs=0.16:rm=-0.07:gm=-0.05:bm=0.13:rh=0.03:gh=-0.01:bh=0.05,vibrance=intensity=0.22:rbal=1.6",
    "none": "",
}
def grade_of(name):
    n = str(name or "punchy_cinematic")
    if n == "dark_teal_gold": n = "cool_steel_cinema"     # old crushed/yellow look retired for movie edits
    return GRADES.get(n, GRADES["punchy_cinematic"])

# ---------------- layout ----------------
def layout_for(mode, aspect=16 / 9, bar=0):
    """Skywalker whitebar_layout geometry on 2160x3840 canvas: uncropped plate centered, hook bar flush on top."""
    bar = int(bar) + (int(bar) % 2)
    if mode == "zoom_crop":
        return {"bw": CW, "bh": CH - bar, "bx": 0, "by": bar, "full": True, "bar": bar}
    region_h = CH - bar
    bh = min(region_h, max(2, int(round(CW / max(0.5, float(aspect)) / 2)) * 2))
    by = ((CH - bh) // 2) // 2 * 2
    by = max(bar, min(CH - bh, by))
    return {"bw": CW, "bh": bh, "bx": 0, "by": by, "full": False, "bar": bar}

# ---------------- audio / whisper ----------------
VOX_RAW = set()          # sources whose vocals stem came out muted while the raw track has speech -> use raw audio
_VOX_MAP = {}            # src -> alternate audio map chosen by the per-block voice check
SUB_MODE = {}            # BiBi Dec 21: src -> 'jpn_esub' (anime: Japanese audio + English soft subtitles)

def _esub_src(src):
    return SUB_MODE.get(src) == "jpn_esub"

def pcm(src, start, dur, sr=16000, ch=1, af=None):
    amap = _VOX_MAP.get(src) or R.eng_audio_map(src)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0, start):.3f}", "-i", src, "-t", f"{dur:.3f}", "-map", amap, "-vn"]
    if af: cmd += ["-af", af]
    cmd += ["-ac", str(ch), "-ar", str(sr), "-f", "f32le", "-"]
    a = np.frombuffer(subprocess.run(cmd, capture_output=True, timeout=300).stdout, np.float32)
    return a.reshape(-1, ch) if ch > 1 else a

SONG_MIN_FULL_SEC = 70.0   # edits are <= 60 s (exact copies aside): a song shorter than this is treated as a short clip

def _song_file_dur(path):
    try:
        return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                              "default=nk=1:nw=1", path], text=True, timeout=30).strip())
    except Exception:
        return 0.0

def longer_local_song(need_sec, avoid=None):
    """Longest track of the repo's own music/ folder that is at least need_sec long, or None."""
    md = os.path.join(os.path.dirname(R.ROOT), "music")
    best = None
    for f in sorted(glob.glob(os.path.join(md, "*.mp3")) + glob.glob(os.path.join(md, "lib", "*.mp3"))):
        if avoid and os.path.abspath(f) == os.path.abspath(avoid): continue
        if R.song_file_banned(f): continue
        d = _song_file_dur(f)
        if d >= need_sec and (best is None or d > best[0]): best = (d, f)
    return None if best is None else best[1]

def song_bed(song, start, n, sr=SR, ch=2):
    """Music bed of exactly n samples: the song played straight through from start.
    Never tiles an intro to chase a beat drop, never restarts, never loops a short song (a short song is
    replaced by a full-length local track when one exists; otherwise no loop seam is added)."""
    start = max(0.0, float(start or 0))
    need = n / float(sr)
    mus = pcm(song, start, need + 2.0, sr, ch)
    if len(mus) < n:
        alt = longer_local_song(start + need + 1.0, avoid=song)
        if alt:
            m2 = pcm(alt, start, need + 2.0, sr, ch)
            if len(m2) >= n:
                log("SONG:short->full"); note(stage="song", short_song_replaced=True)
                mus = m2
        if len(mus) < n:
            log("SONG:short"); note(stage="song", short_song=True, song_sec=round(len(mus) / float(sr), 2))
    mus = np.array(mus[:n], np.float32).reshape(-1, ch)
    if len(mus) < n:
        mus = np.concatenate([mus, np.zeros((n - len(mus), ch), np.float32)])
    return mus


_M = {}
class W(str):
    raw = ""
_WORDS_CACHE = {}
def words_of(arr, model="small.en", vad=True):
    """Whisper word timings. BiBi Dec 18: the same clip audio is transcribed several times in one render
    (matching, trimming, captions, sync checks). Reuse the result for identical audio so it is not recomputed."""
    import hashlib
    a_ = np.ascontiguousarray(np.asarray(arr, dtype=np.float32))
    ck = (model, bool(vad), a_.shape, hashlib.sha1(a_.tobytes()).hexdigest())
    hit = _WORDS_CACHE.get(ck)
    if hit is not None:
        return [(x, y, _copy_word(w)) for x, y, w in hit]
    out = _words_of_uncached(arr, model, vad)
    if len(_WORDS_CACHE) >= 400:
        _WORDS_CACHE.pop(next(iter(_WORDS_CACHE)))
    _WORDS_CACHE[ck] = [(x, y, _copy_word(w)) for x, y, w in out]
    return out

def _copy_word(w):
    x = W(str(w)); x.raw = getattr(w, "raw", "")
    if getattr(w, "prob", None) is not None: x.prob = float(w.prob)
    return x

def _words_of_uncached(arr, model="small.en", vad=True):
    from faster_whisper import WhisperModel
    if model not in _M:
        _M[model] = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    kw = {"vad_filter": True, "vad_parameters": {"min_silence_duration_ms": 300}} if vad else {"vad_filter": False}
    segs, _ = _M[model].transcribe(arr, word_timestamps=True, beam_size=3, language="en",
                                   condition_on_previous_text=False, **kw)
    out = []
    for s_ in segs:
        for w in (s_.words or []):
            n_ = norm(w.word).replace(" ", "")
            if n_:
                x = W(n_); x.raw = w.word.strip()
                try: x.prob = float(w.probability)
                except Exception: pass
                out.append((float(w.start), float(w.end), x))
    return out

# ---------------- demucs vocal isolation (htdemucs, CPU) ----------------
_DM = None
_STEM = {}
def _stem(src, start, dur):
    """htdemucs vocals stem (2, n) @ 44.1 kHz of src[start:start+dur], cached (same clip is used several times)"""
    global _DM
    key_ = (src, round(float(start), 3), round(float(dur), 3), _VOX_MAP.get(src))
    if key_ in _STEM: return _STEM[key_]
    import torch
    from demucs.pretrained import get_model
    from demucs.apply import apply_model
    if _DM is None:
        _DM = get_model("htdemucs"); _DM.eval(); torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
    a = pcm(src, start, dur, 44100, 2)
    if len(a) < 44100 // 2: return None
    with torch.no_grad():
        o = apply_model(_DM, torch.from_numpy(np.ascontiguousarray(a.T))[None], split=True, overlap=0.1, device="cpu", num_workers=0, progress=False)
    v = o[0, _DM.sources.index("vocals")].numpy().astype(np.float32)
    QA["demucs"] = QA.get("demucs", 0) + 1
    while len(_STEM) >= 48: _STEM.pop(next(iter(_STEM)))
    _STEM[key_] = v
    return v

def vocals(src, start, dur):
    """mono 16 kHz vocals stem of src[start:start+dur]; falls back to raw audio (flag in QA) if demucs is unavailable"""
    if src in VOX_RAW: return pcm(src, start, dur)
    try:
        from scipy.signal import resample_poly
        v = _stem(src, start, dur)
        if v is None: return pcm(src, start, dur)
        return resample_poly(v.mean(0), 160, 441).astype(np.float32)
    except Exception as e:
        note(stage="demucs", err=f"{type(e).__name__}: {str(e)[:160]}"); QA["demucs_fail"] = QA.get("demucs_fail", 0) + 1
        return pcm(src, start, dur)

def vocals48(src, start, dur):
    """BiBi Dec 18: dialogue audio for the mix = ONLY the characters' voices (htdemucs vocals stem, the movie's own
    score/SFX removed), stereo 48 kHz. Fallback if demucs fails: speech band-pass of the raw track (flag in QA)."""
    if src in VOX_RAW:
        QA["vox_sep"] = "raw_track_fix"
        return np.array(pcm(src, start, dur, SR, 2, "highpass=f=110,lowpass=f=7500,afftdn=nr=10"), np.float32)
    try:
        from scipy.signal import resample_poly
        v = _stem(src, start, dur)
        if v is not None:
            QA["vox_sep"] = "htdemucs"
            return np.ascontiguousarray(resample_poly(v.T, 160, 147, axis=0).astype(np.float32))
    except Exception as e:
        note(stage="vox48", err=f"{type(e).__name__}: {str(e)[:160]}")
    QA["vox_sep"] = "bandpass_fallback"; log("VX:fb")
    return np.array(pcm(src, start, dur, SR, 2, "highpass=f=110,lowpass=f=7500,afftdn=nr=10"), np.float32)

# BiBi Dec 18: speech-recognition results are saved per title in the Telegram Edit_Data_Vault, tied to the exact
# source file, so a later edit of the same movie/episode reuses them instead of running demucs + whisper again.
SRC_KEY_OF = {}          # source path/url -> source key k (set by build)
SRC_FP = {}              # source path/url -> fingerprint of the exact Telegram file (set by render.py)
_VOICE_HITS = [0]

def _audio_sig(src):
    return f"{_VOX_MAP.get(src) or ''}|{'raw' if src in VOX_RAW else 'vox'}"

def _pack_words(ws):
    return [[round(float(a), 3), round(float(b), 3), str(w), getattr(w, "raw", "") or ""]
            + ([round(float(w.prob), 3)] if getattr(w, "prob", None) is not None else []) for a, b, w in ws]

def _unpack_words(rows):
    out = []
    for row in rows:
        a, b, w, raw = row[:4]
        x = W(str(w)); x.raw = str(raw or "")
        if len(row) > 4 and row[4] is not None:
            try: x.prob = float(row[4])
            except Exception: pass
        out.append((float(a), float(b), x))
    return out

def src_words(src, start, dur, model="small.en", vad=True):
    """words_of(vocals(src, start, dur)) with the result saved for later renders of the same source file."""
    k = SRC_KEY_OF.get(src)
    fp = SRC_FP.get(src)
    vk = f"{model}|{int(bool(vad))}|{_audio_sig(src)}|{float(start):.3f}|{float(dur):.3f}"
    if k and fp:
        cin = CACHE_IN.get(k) or {}
        if cin.get("src_fp") == fp:
            hit = (cin.get("voice") or {}).get(vk)
            if hit is not None:
                try:
                    out = _unpack_words(hit)
                    _VOICE_HITS[0] += 1
                    if _VOICE_HITS[0] == 1: log("VC:voice")
                    _co(k).setdefault("voice", {})[vk] = hit
                    _co(k)["src_fp"] = fp
                    return out
                except Exception:
                    pass
    out = words_of(vocals(src, start, dur), model, vad)
    if k and fp:
        co = _co(k)
        co.setdefault("voice", {})[vk] = _pack_words(out)
        co["src_fp"] = fp
    return out

_VW = {}
def vwords(src, a, b, step=50, ctx=5):
    """absolute-time words from demucs vocals over [a,b], cached in 50 s chunks (+5 s context each side)"""
    a = max(0.0, a); out = []
    c0 = int(a // step)
    c1 = int(b // step)
    for c in range(c0, c1 + 1):
        key_ = (src, c)
        if key_ not in _VW:
            s0 = max(0.0, c * step - ctx)
            ws = src_words(src, s0, step + 2 * ctx)
            _VW[key_] = [(s0 + x, s0 + y, w) for x, y, w in ws if c * step <= s0 + x < (c + 1) * step]
        out += _VW[key_]
    return [w for w in out if a - 1 <= w[0] <= b + 1]

def toks(s):
    # BiBi Dec 18: one token per written word, same as whisper words ("I'm" -> "im", not "i" + "m")
    return [t for t in (norm(x).replace(" ", "") for x in str(s or "").split()) if t]

def find_seq(exp, ws, last=False, lo=0):
    """best in-order fuzzy match of expected tokens inside whisper words -> (ratio, i_first, i_last)"""
    from rapidfuzz import fuzz
    best = (0.0, None, None)
    n = len(exp)
    for j in range(lo, len(ws)):
        k, got, first, lastm = j, 0, None, None
        for e in exp:
            for q in range(k, min(len(ws), k + 3)):
                if fuzz.ratio(e, ws[q][2]) >= 80:
                    got += 1; first = q if first is None else first; lastm = q; k = q + 1; break
        r = got / max(1, n)
        if first is not None and (r > best[0] + 1e-9 or (last and abs(r - best[0]) < 1e-9 and r > 0)):
            best = (r, first, lastm)
    return best

# ---------------- subtitle matching ----------------
STRONG_MATCH = 90
ALIGN_COVER_MIN = 0.5

def bg_mode(plan):
    """BiBi Dec 21: every Skywalker edit gets the blurred copy of the playing video behind the full landscape picture
    (top and bottom). Plain black only when SKY_BACKGROUND=black is set (tests)."""
    return "black" if os.environ.get("SKY_BACKGROUND", "").strip().lower() == "black" else "blur"

def tok_overlap(want, got):
    """word-overlap score 0-100: share of the planned words found (in order) in a subtitle window, minus a penalty
    when the window holds many extra words. Catches lines whose wording differs a little (fillers, swear words)."""
    if len(want) < 3 or not got: return 0
    sm = difflib.SequenceMatcher(None, want, got, autojunk=False)
    hit = sum(b.size for b in sm.get_matching_blocks()) / len(want)
    extra = max(0, len(got) - 2 * len(want)) / max(1, len(got))
    return int(round(100 * hit - 40 * extra)) - 2

def sub_cands(L, text, ap, win=240):
    from rapidfuzz import fuzz
    c = norm(text)
    if not c: return []
    want = c.split()
    def _scan(use_win):
        out = {}
        for i, (a, b, t) in enumerate(L):
            if use_win is not None and ap is not None and not (ap - use_win <= a <= ap + use_win): continue
            for k in (1, 2, 3):
                if i + k > len(L): break
                if k > 1 and L[i + k - 1][0] - L[i + k - 2][1] > 8.0: break   # split lines ("And I... / am... / Iron Man.") keep short pauses
                txt = norm(" ".join(x[2] for x in L[i:i + k]))
                sc = fuzz.ratio(c, txt)
                if len(txt) > len(c) and len(c) >= 6: sc = max(sc, fuzz.partial_ratio(c, txt) - 3)
                sc = max(sc, tok_overlap(want, txt.split()))
                key = (i, i + k - 1)
                if sc >= 72 and sc > out.get(key, 0): out[key] = sc
        return [(sc, a, b) for (a, b), sc in out.items()]
    res = _scan(None)       # whole subtitle track: AI timestamps can be minutes off
    # BiBi Dec 21: a strong match anywhere in the film wins over a weaker one near the planned time
    if ap is not None and win is not None and not any(sc >= STRONG_MATCH for sc, _a, _b in res):
        res = [(min(100, sc + 4) if ap - win <= L[a][0] <= ap + win else sc, a, b) for sc, a, b in res]
    return res

def closest_lines(L, text, ap, n=3, win=240):
    from rapidfuzz import fuzz
    c = norm(text); sc = []
    for i, (a, b, t) in enumerate(L):
        if ap is not None and not (ap - win <= a <= ap + win): continue
        x = fuzz.partial_ratio(c, norm(t)) if len(norm(t)) >= len(c) else fuzz.ratio(c, norm(t))
        sc.append((round(x), round(a, 1), t[:90]))
    return sorted(sc, reverse=True)[:n]

def sub_caption(L, a1, b2):
    caption = []
    for x in L[a1:b2 + 1]:
        caption += [w for w in re.sub(r"^\s*-\s*|\s-\s", " ", x[2]).split() if norm(w)]
    return caption

def cue_times(L, a1, b2, st):
    """subtitle-cue timing (words spread evenly inside each cue) relative to clip start"""
    out = []
    prev_cue = None
    for a, b, t in L[a1:b2 + 1]:
        # BiBi Dec 18: some subtitle files list the same line twice at overlapping times. Keep it once.
        if prev_cue is not None and norm(t) == norm(prev_cue[2]) and a < prev_cue[1]:
            continue
        prev_cue = (a, b, t)
        ww = [w for w in re.sub(r"^\s*-\s*|\s-\s", " ", t).split() if norm(w)]
        step = max(0.05, (b - a) / max(1, len(ww)))
        out += [(a - st + q * step, a - st + (q + 1) * step, w) for q, w in enumerate(ww)]
    return out

def seq_scores(exp, ws, lo, hi):
    """per start index: (ratio, first, last) of the in-order fuzzy match of exp tokens beginning at ws[j]"""
    from rapidfuzz import fuzz
    res = []
    for j in range(lo, hi):
        k, got, first, lastm = j, 0, None, None
        for e in exp:
            for q in range(k, min(len(ws), k + 3)):
                if fuzz.ratio(e, ws[q][2]) >= 80:
                    got += 1; first = q if first is None else first; lastm = q; k = q + 1; break
        if first == j: res.append((got / max(1, len(exp)), j, lastm))
    return res

def transcript_match(src, start_txt, end_txt, ap, pad, cap, radii=(60, 120, 240)):
    """fallback 3: demucs vocals transcript of the +-window (progressive 1/2/4 min) -> find start/end text (>=80)"""
    es, ee = toks(start_txt), toks(end_txt or start_txt)
    for r in radii:
        if ap is None: return None
        ws = vwords(src, ap - r, ap + r)
        best = None
        for rs, i0, _ in seq_scores(es, ws, 0, len(ws)):
            if rs < 0.68: continue
            hi = max([q for q in range(i0, len(ws)) if ws[q][0] <= ws[i0][0] + cap + 1] or [i0]) + 1
            if end_txt:
                ends = [e for e in seq_scores(ee, ws, i0, hi) if e[0] >= 0.68 and e[2] is not None and e[2] >= i0]
                if not ends: continue
                re_, _, j1 = max(ends, key=lambda e: (e[0], e[2]))
            else:
                re_, j1 = rs, seq_scores(es, ws, i0, i0 + 1)[0][2]
            cand = (rs + re_, -abs(ws[i0][0] - ap), i0, j1)
            if best is None or cand > best: best = cand
        if best:
            _, _, i0, j1 = best
            st = ws[i0][0] - float(pad[0]); en = ws[j1][1] + float(pad[-1])
            if en - st > cap: en = st + cap
            seg = [(a - st, b - st, w) for a, b, w in ws[i0:j1 + 1]]
            return {"st": st, "en": en, "ws": seg, "caption": [w[2].raw for w in seg], "heard": " ".join(w[2] for w in seg)[:300],
                    "verified": True, "method": "vocals_transcript", "radius": r, "matched": ""}
    return None

def _line_scores(ws, start_txt, end_txt):
    es = toks(start_txt)
    rs, i0, _ = find_seq(es, ws)
    if end_txt:
        if i0 is None:
            return rs, 0.0, None, None
        re_, _, j1 = find_seq(toks(end_txt), ws, last=True, lo=i0)
        return rs, re_, i0, j1
    return rs, rs, i0, find_seq(es, ws)[2]

def _sub_caption_near(L, start_txt, end_txt, st, en):
    """subtitle wording of the lines inside [st, en], when those subtitle lines match the planned lines"""
    S = [c for c in sub_cands(L, start_txt, None) if st - 3 <= L[c[1]][0] <= en + 1]
    if not S: return None, None
    s1, a1, b1 = max(S, key=lambda c: c[0])
    b2 = b1
    if end_txt:
        E = [c for c in sub_cands(L, end_txt, None) if c[1] >= a1 and L[c[2]][1] <= en + 3]
        if E: b2 = max(max(E, key=lambda c: c[0])[2], b1)
    else:
        while b2 + 1 < len(L) and L[b2 + 1][1] <= en + 0.5: b2 += 1
    return sub_caption(L, a1, b2), cue_times(L, a1, b2, st)


_PARA_STOP = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being", "to", "of", "in", "on", "at", "for",
    "and", "or", "but", "not", "no", "it", "its", "this", "that", "these", "those", "i", "me", "my", "you",
    "your", "he", "him", "his", "she", "her", "we", "us", "our", "they", "them", "their", "do", "does", "did",
    "have", "has", "had", "will", "would", "can", "could", "should", "may", "might", "so", "as", "by", "with",
    "from", "into", "up", "out", "if", "than", "then", "just", "all", "any", "too", "very", "about", "here", "there",
})

def _content_toks(text):
    ts = [t for t in toks(text) if len(t) >= 3 and t not in _PARA_STOP]
    if len(ts) < 2:
        ts = [t for t in toks(text) if len(t) >= 2] or toks(text)
    seen, out = set(), []
    for t in ts:
        if t not in seen:
            seen.add(t); out.append(t)
    return out

def _para_word_match(a, b):
    if a == b:
        return True
    if min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)):
        return True
    if min(len(a), len(b)) >= 4:
        try:
            from rapidfuzz import fuzz
            return fuzz.ratio(a, b) >= 82
        except Exception:
            return difflib.SequenceMatcher(None, a, b).ratio() >= 0.82
    return False

def _bag_recall(want_toks, got_toks):
    if not want_toks or not got_toks:
        return 0, 0.0, 0
    mc, lmc = 0, 0
    for w in want_toks:
        if any(_para_word_match(w, g) for g in got_toks):
            mc += 1
            if len(w) >= 5:
                lmc += 1
    return mc, mc / len(want_toks), lmc

def _bag_ok(want_toks, mc, rec, lmc):
    if not want_toks:
        return False
    if len(want_toks) <= 2:
        return mc >= len(want_toks) and lmc >= 1
    return (mc >= 2 and rec >= 0.50) or (mc >= 3 and rec >= 0.42 and lmc >= 1)

def sub_paraphrase_centers(L, start_txt, ap=None, limit=3):
    """Order-independent content-word search over subtitle cues for dub-vs-sub or paraphrased plan lines."""
    want = _content_toks(start_txt)
    if not L or not want:
        return []
    hits = []
    for i in range(len(L)):
        for span in (1, 2, 3):
            j = i + span - 1
            if j >= len(L) or L[j][1] - L[i][0] > 10.0:
                break
            got = toks(" ".join(x[2] for x in L[i:j + 1]))
            mc, rec, lmc = _bag_recall(want, got)
            if _bag_ok(want, mc, rec, lmc):
                t = float(L[i][0])
                dist = abs(t - float(ap)) if ap is not None else 0.0
                hits.append((rec, mc, lmc, -dist, t))
                break
    hits.sort(reverse=True)
    out = []
    for _, _, _, _, t in hits:
        if all(abs(t - x) >= 30.0 for x in out):
            out.append(t)
            if len(out) >= limit:
                break
    return out

def paraphrase_match_words(ws, start_txt, end_txt, ap, pad, cap):
    """Pure-code order-independent content-word matcher on spoken words ws (vocals stem).
    Handles paraphrased plan lines or dub-vs-subtitle wording differences without AI, while still
    requiring strong content-word overlap on the clip's own audio (never picks a random scene)."""
    want_s = _content_toks(start_txt)
    if not ws or not want_s:
        return None
    wlim = max(20, len(toks(start_txt)) + 10)
    best = None
    for i in range(len(ws)):
        j = i
        t_start = float(ws[i][0])
        while j < len(ws) and (j - i) < wlim and float(ws[j][1]) - t_start <= 8.0:
            j += 1
        win_toks = [str(w[2]) for w in ws[i:j]]
        mc, rec, lmc = _bag_recall(want_s, win_toks)
        if not _bag_ok(want_s, mc, rec, lmc):
            continue
        dist = abs(t_start - float(ap)) if ap is not None else 0.0
        cand = (rec, mc, lmc, -dist, i, j)
        if best is None or cand > best:
            best = cand
    if best is None:
        return None
    rec, mc, lmc, _, bi, bj = best
    # Anchor at the first matched word, then walk back to the start of its spoken sentence
    first_m = bi
    for q in range(bi, bj):
        if any(_para_word_match(w, str(ws[q][2])) for w in want_s):
            first_m = q; break
    i0 = first_m
    while i0 > 0:
        if float(ws[i0][0]) - float(ws[i0 - 1][1]) > 0.45:
            break
        prev_raw = str(getattr(ws[i0 - 1][2], "raw", "") or ws[i0 - 1][2]).rstrip()
        if prev_raw.endswith((".", "?", "!")):
            break
        if float(ws[first_m][0]) - float(ws[i0 - 1][0]) > 3.0:
            break
        i0 -= 1
    # Find end boundary: prefer planned end line (order or content match), else continuous speech to clean sentence end
    max_dur = min(max(float(cap), 12.0), 32.0)
    hi = i0
    while hi + 1 < len(ws) and float(ws[hi + 1][1]) - float(ws[i0][0]) <= max_dur:
        hi += 1
    j1 = None
    if end_txt:
        ee = toks(end_txt)
        if ee:
            try:
                re_, _, ej = find_seq(ee, ws, last=True, lo=i0)
            except Exception:
                re_, ej = 0.0, None
            if ej is not None and re_ >= 0.55 and ej <= hi:
                j1 = ej
        if j1 is None:
            want_e = _content_toks(end_txt)
            if want_e:
                ebest = None
                for q in range(i0, hi + 1):
                    r_ = q
                    while r_ <= hi and (r_ - q) < 12 and float(ws[r_][1]) - float(ws[q][0]) <= 5.0:
                        r_ += 1
                    emc, erec, elmc = _bag_recall(want_e, [str(w[2]) for w in ws[q:r_]])
                    if _bag_ok(want_e, emc, erec, elmc):
                        last_em = r_ - 1
                        for u in range(r_ - 1, q - 1, -1):
                            if any(_para_word_match(w, str(ws[u][2])) for w in want_e):
                                last_em = u; break
                        ec = (erec, emc, last_em)
                        if ebest is None or ec > ebest:
                            ebest = ec
                if ebest is not None:
                    j1 = ebest[2]
        if j1 is not None:
            while j1 < hi:
                cur_raw = str(getattr(ws[j1][2], "raw", "") or ws[j1][2]).rstrip()
                if cur_raw.endswith((".", "?", "!")) or float(ws[j1 + 1][0]) - float(ws[j1][1]) > 0.45:
                    break
                if float(ws[j1 + 1][1]) - float(ws[i0][0]) > float(cap) - 0.5:
                    break
                j1 += 1
    if j1 is None:
        target_lim = min(float(cap) - float(pad[0]) - float(pad[-1]), 24.0)
        target_lim = max(target_lim, 8.0)
        q = max(i0, min(bj - 1, hi))
        last_sent = None
        while q < hi and float(ws[q + 1][1]) - float(ws[i0][0]) <= target_lim:
            if float(ws[q + 1][0]) - float(ws[q][1]) >= 2.5 and float(ws[q][1]) - float(ws[i0][0]) >= 6.0:
                break
            cur_raw = str(getattr(ws[q][2], "raw", "") or ws[q][2]).rstrip()
            if cur_raw.endswith((".", "?", "!")) or float(ws[q + 1][0]) - float(ws[q][1]) >= 0.5:
                last_sent = q
            q += 1
        cur_raw = str(getattr(ws[q][2], "raw", "") or ws[q][2]).rstrip()
        if cur_raw.endswith((".", "?", "!")):
            j1 = q
        elif last_sent is not None and float(ws[last_sent][1]) - float(ws[i0][0]) >= 6.0:
            j1 = last_sent
        else:
            j1 = q
    st = max(0.0, float(ws[i0][0]) - float(pad[0]))
    en = float(ws[j1][1]) + float(pad[-1])
    if en - st > float(cap):
        en = st + float(cap)
    seg = [(float(a) - st, float(b) - st, w) for a, b, w in ws[i0:j1 + 1]]
    raws = [str(getattr(w, "raw", "") or w) for _, _, w in seg]
    return {
        "st": st, "en": en, "ws": seg, "caption": raws, "cues": [], "cue_st": st, "ws_st": st,
        "verified": True, "unverified": False, "method": "vocals_transcript",
        "paraphrase_start": " ".join(raws[:min(10, len(raws))]),
        "paraphrase_end": " ".join(raws[max(0, len(raws) - 10):]),
        "matched": " ".join(raws)[:300],
        "heard": " ".join(str(w) for _, _, w in seg)[:300],
    }

def paraphrase_match(src, start_txt, end_txt, centers, pad, cap, radii=(60, 180, 480)):
    """Search vocals-stem transcripts around candidate centers for a paraphrased / dub-vs-sub planned scene."""
    uniq = []
    for c in (centers or []):
        if c is None:
            continue
        cf = float(c)
        if all(abs(cf - x) >= 30.0 for x in uniq):
            uniq.append(cf)
    if not uniq:
        return None
    for r in radii:
        for c in uniq:
            try:
                ws = vwords(src, max(0.0, c - r), c + r)
            except Exception:
                continue
            m = paraphrase_match_words(ws, start_txt, end_txt, c, pad, cap)
            if m is not None:
                m["radius"] = r
                return m
    return None

def cached_block(src, L, s, hit, cap):
    """BiBi Dec 18: a dialogue block saved by an earlier render of this title is reused only if the audio
    of that saved clip really says the planned start and end lines (exact or paraphrased content match).
    Otherwise the normal search runs."""
    try:
        if not hit or len(hit) < 2: return None
        st, en = float(hit[0]), float(hit[1])
        if en - st < 0.5 or en - st > max(cap + 4, 48.0) + 1: return None
        ws = src_words(src, st, en - st)
        try:
            rs, re_, i0, j1 = _line_scores(ws, s["dialogue_start_text"], s.get("dialogue_end_text"))
        except Exception:
            rs, re_, i0, j1 = 0.0, 0.0, None, None
        exact_ok = (rs >= 0.68 and re_ >= 0.68 and i0 is not None and j1 is not None and j1 >= i0)
        para_ok = False
        if not exact_ok and ws:
            want_s = _content_toks(s["dialogue_start_text"])
            mc, rec, lmc = _bag_recall(want_s, [str(w[2]) for w in ws])
            para_ok = _bag_ok(want_s, mc, rec, lmc)
        if not (exact_ok or para_ok): return None
        capt, cues = _sub_caption_near(L, s["dialogue_start_text"], s.get("dialogue_end_text"), st, en) if exact_ok else (None, None)
        raws = [str(getattr(w[2], "raw", "") or w[2]) for w in ws]
        if not capt:
            capt = raws if para_ok else [w for w in (s["dialogue_start_text"] + " " + (s.get("dialogue_end_text") or "")).split() if norm(w)]
            cues = []
        seg = [(a, b, w) for a, b, w in ws]
        out = {"st": st, "en": en, "ws": seg, "caption": capt, "cues": cues or [], "cue_st": st,
               "verified": True, "method": "vocals_transcript", "cached": True,
               "matched": " ".join(capt)[:300], "heard": " ".join(str(w[2]) for w in ws)[:300]}
        if para_ok and raws:
            out["paraphrase_start"] = " ".join(raws[:min(10, len(raws))])
            out["paraphrase_end"] = " ".join(raws[max(0, len(raws) - 10):])
        return out
    except Exception as e:
        note(stage="vc_block", err=type(e).__name__)
        return None


def _align_model():
    from faster_whisper import WhisperModel
    if "small.en" not in _M:
        _M["small.en"] = WhisperModel("small.en", device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    return _M["small.en"]

def forced_align(arr, text):
    """BiBi Dec 19: line up the planned words with the clip's own audio and return each word's time and
    how well the audio supports it. Whisper's transcription can miss words under music or battle sound,
    but this alignment still measures whether the planned words are spoken there.
    BiBi Dec 19 (sync fix): whisper aligns at most ~29 s in one pass; longer audio used to be silently
    truncated, so words past 29 s never got a time. Long audio is now aligned in 29 s chunks with a
    2 s overlap and each text word keeps the chunk where the audio supports it best."""
    from faster_whisper.tokenizer import Tokenizer
    from faster_whisper.audio import pad_or_trim
    a = np.asarray(arr, dtype=np.float32)
    if len(a) < 16000 // 2 or not str(text).strip(): return []
    model = _align_model()
    tok = Tokenizer(model.hf_tokenizer, model.model.is_multilingual, task="transcribe", language="en")
    tokens = tok.encode(" " + str(text).strip())
    chunk = 16000 * 29            # one alignment pass window
    step = 16000 * 27             # 2 s overlap between chunks
    n = len(a)
    spans = []
    s0 = 0
    while True:
        spans.append((s0, min(n, s0 + chunk)))
        if s0 + chunk >= n: break
        s0 += step
        if s0 >= n: break
    chunk_res = []
    for t0, t1 in spans:
        sub = np.ascontiguousarray(a[t0:t1])
        feats = pad_or_trim(model.feature_extractor(sub))
        enc = model.encode(feats)
        n_frames = min(int(len(sub) / 16000 * 100), 3000)
        al = model.find_alignment(tok, [tokens], enc, n_frames)[0]
        chunk_res.append((t0, al))
    n_words = len(chunk_res[0][1]) if chunk_res else 0
    best = [None] * n_words          # per text word: (probability, start, end, raw) of the best-supporting chunk
    for t0, al in chunk_res:
        for i, w in enumerate(al):
            if i >= n_words: break
            raw = str(w["word"]).strip()
            if not any(c.isalnum() for c in raw): continue
            p = float(w["probability"])
            if best[i] is None or p > best[i][0]:
                t0_sec = t0 / 16000.0
                best[i] = (p, t0_sec + float(w["start"]), t0_sec + float(w["end"]), raw)
    out = []
    for e in best:
        if e is None: continue
        p, a_, b_, raw = e
        x = W(norm(raw).replace(" ", "")); x.raw = raw
        out.append((a_, b_, x, p))
    return out

def align_confidence(words):
    """fraction of aligned words the audio supports, and the median support of the longer words.
    A word stretched over several seconds is not counted as supported, because its time is not reliable."""
    if not words: return 0.0, 0.0
    def ok_(a, b, p):
        return p >= 0.3 and (b - a) <= 1.5
    frac = sum(1 for a, b, w, p in words if ok_(a, b, p)) / len(words)
    content = [p if (b - a) <= 1.5 else 0.0 for a, b, w, p in words if len(str(w)) >= 4]
    ps = [p if (b - a) <= 1.5 else 0.0 for a, b, w, p in words]
    med = float(np.median(content if content else ps))
    return frac, med

ALIGN_FRAC_MIN, ALIGN_MED_MIN = 0.5, 0.3
# BiBi Dec 19 (sync fix): alignment is only allowed to REPLACE caption times that already come from
# words heard in the clip when the audio clearly supports the caption words. The old loose gate
# (0.5 / 0.3) let weak alignments push captions several hundred ms off the speech.
ALIGN_FRAC_OVERRIDE, ALIGN_MED_OVERRIDE = 0.7, 0.5

def _fix_align_times(words):
    """Alignment can stretch a word backwards over silence before it. Keep such a word next to its end,
    and put words the audio does not support between the supported words around them."""
    out = []
    for a, b, w, p in words:
        if b - a > 1.5:
            a = max(a, b - min(1.0, 0.12 * max(1, len(str(w)))))
        out.append([a, max(b, a + 0.08), w, p])
    good = [i for i, x in enumerate(out) if x[3] >= 0.3]
    if good:
        for i, x in enumerate(out):
            if x[3] >= 0.3: continue
            prv = max([g for g in good if g < i], default=None)
            nxt = min([g for g in good if g > i], default=None)
            if prv is not None and nxt is not None:
                g0, g1 = out[prv][1], out[nxt][0]
                step = max(0.0, g1 - g0) / (nxt - prv)
                x[0] = g0 + step * (i - prv - 1); x[1] = max(x[0] + 0.08, x[0] + step)
            elif prv is not None:
                x[0] = out[prv][1] + 0.02; x[1] = x[0] + 0.25
            elif nxt is not None:
                x[1] = max(0.0, out[nxt][0] - 0.02); x[0] = max(0.0, x[1] - 0.25)
    return [(a, b, w, p) for a, b, w, p in out]

def alignment_find(src, text, centers, win, pad, cap):
    """Search short windows around the candidate places (subtitle match, plan time, offset-corrected subtitle time)
    and keep the place where the clip's audio best supports the planned words. The chosen place is aligned
    again in a window that starts close to the words, and it is kept only if both alignments put the words
    at the same time."""
    best = None
    seen = []
    cache = {}
    def get(t0, dur, kind):
        key_ = (round(t0, 2), round(dur, 2), kind)
        if key_ not in cache:
            try:
                arr = vocals(src, t0, dur) if kind == "vox" else pcm(src, t0, dur)
                cache[key_] = forced_align(arr, text)
            except Exception as e:
                note(stage="align_find", err=type(e).__name__); cache[key_] = []
        return cache[key_]
    for c in centers:
        if c is None: continue
        for off in (0.0, -4.0, 4.0, -8.0, 8.0, -12.0, 12.0, -16.0, 16.0):
            t0 = max(0.0, float(c) + off - 2.0)
            if any(abs(t0 - x) < 1.0 for x in seen): continue
            seen.append(t0)
            for kind in ("vox", "raw"):
                words = get(t0, win, kind)
                frac, med = align_confidence(words)
                if frac < ALIGN_FRAC_MIN or med < ALIGN_MED_MIN: continue
                score = frac + med
                if best is None or score > best[0]:
                    best = (score, t0, words, frac, med, kind)
                if kind == "vox" and frac >= 0.7 and med >= 0.5:
                    break
    if best is None: return None
    _, t0, words, frac, med, kind = best
    fixed = _fix_align_times(words)
    sup = [x for x in fixed if x[3] >= 0.3] or fixed
    # second alignment in a window that begins shortly before the supported words
    t1 = max(0.0, t0 + sup[0][0] - 1.0)
    dur1 = min(29.0, max(4.0, (sup[-1][1] - sup[0][0]) + 3.0))
    words2 = get(t1, dur1, kind)
    frac2, med2 = align_confidence(words2)
    if frac2 < ALIGN_FRAC_MIN or med2 < ALIGN_MED_MIN:
        return None
    fixed2 = _fix_align_times(words2)
    sup2 = [x for x in fixed2 if x[3] >= 0.3] or fixed2
    diffs = []
    for a1, b1, w1, p1 in sup:
        for a2, b2, w2, p2 in sup2:
            if str(w1) == str(w2):
                diffs.append(abs((t0 + b1) - (t1 + b2)))
                break
    # BiBi Dec 19 (sync fix): the two passes used to be allowed to disagree by up to 0.6 s (median),
    # which built a visible early/late wobble straight into these clips. Agreement is now 0.3 s.
    if not diffs or statistics.median(diffs) > 0.3:
        return None
    use_t, use = (t1, fixed2)
    first = use[0][0]; last = max(w[1] for w in use)
    st = max(0.0, use_t + first - float(pad[0]))
    en = use_t + last + float(pad[-1])
    if en - st > cap and en - st > 48.0: en = st + cap
    seg = []
    for a, b, w, p in use:
        x = W(str(w)); x.raw = getattr(w, "raw", "") or str(w)
        seg.append((use_t + a - st, use_t + max(b, a + 0.08) - st, x))
    return {"st": st, "en": en, "ws": seg, "caption": [getattr(w, "raw", "") or str(w) for _, _, w in seg],
            "cues": [], "cue_st": st, "ws_st": st, "verified": True, "unverified": False,
            "method": "forced_alignment", "align_frac": round(frac2, 2), "align_med": round(med2, 3),
            "align_audio": kind, "matched": text[:300],
            "heard": " ".join(getattr(w, "raw", "") or str(w) for _, _, w in seg)[:300]}

def subtitle_spot_check(src, L, start_txt, end_txt, pad, cap, avoid=None):
    """BiBi Dec 18: before a long audio search (up to +-8 min), check the short audio at every place in the
    whole subtitle track where the planned start line appears. The audio still has to say the planned lines."""
    try:
        S = sorted(sub_cands(L, start_txt, None), key=lambda c: -c[0])
        seen = []
        for s1, a1, b1 in S[:6]:
            t_ = L[a1][0]
            if any(abs(t_ - x) < 2 for x in seen): continue
            seen.append(t_)
            b2 = b1
            if end_txt:
                E = [c for c in sub_cands(L, end_txt, None) if c[1] >= a1 and L[c[2]][1] - L[a1][0] <= max(cap + 4, 48.0)]
                if E: b2 = max(max(E, key=lambda c: (c[0], -c[1]))[2], b1)
            t0, t1 = max(0.0, L[a1][0] - 2.0), L[b2][1] + 2.0
            if t1 - t0 > max(cap + 4, 48.0) + 4: t1 = t0 + max(cap + 4, 48.0) + 4
            ws = src_words(src, t0, t1 - t0)
            rs, re_, i0, j1 = _line_scores(ws, start_txt, end_txt)
            if rs >= 0.68 and re_ >= 0.68 and i0 is not None and j1 is not None and j1 >= i0:
                st = t0 + ws[i0][0] - float(pad[0]); en = t0 + ws[j1][1] + float(pad[-1])
                if en - st > cap and en - st > 48.0: en = st + cap
                return {"st": st, "en": en, "ws": [(t0 + a - st, t0 + b - st, w) for a, b, w in ws],
                        "caption": sub_caption(L, a1, b2), "cues": cue_times(L, a1, b2, st), "cue_st": st,
                        "verified": True, "method": "subtitle+vocals",
                        "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300],
                        "heard": " ".join(str(w[2]) for w in ws)[:300]}
    except Exception as e:
        note(stage="sub_spot", err=type(e).__name__)
    return None

def match_block(src, L, start_txt, end_txt, ap, pad, cap):
    """verified -> subtitle match + whisper-on-demucs-vocals check. else unverified subtitle-only (both >=95),
    else vocals-transcript search. never pads with filler."""
    S = sub_cands(L, start_txt, ap); E = sub_cands(L, end_txt, ap) if end_txt else S
    pairs = []
    for s1, a1, b1 in S:
        for s2, a2, b2 in E:
            if b2 < a1: continue
            span_lim = max(cap + 4, 48.0) if (s1 >= 90 and s2 >= 90) else cap + 4   # strong start+end match: keep a dramatic pause inside the speech
            if L[b2][1] - L[a1][0] > span_lim: continue
            dist = abs(L[a1][0] - ap) if ap is not None else 0
            pairs.append((-(s1 + s2), dist, a1, b1, a2, b2, s1, s2))
    pairs.sort()
    tried = []; unv = None
    es, ee = toks(start_txt), toks(end_txt or start_txt)
    for p in pairs[:3]:
        _, _, a1, b1, a2, b2, s1, s2 = p
        for pa, pb in ((2.0, 2.0), (0.8, 1.0)):
            t0, t1 = max(0.0, L[a1][0] - pa), L[b2][1] + pb
            ws = src_words(src, t0, t1 - t0)
            rs, i0, _ = find_seq(es, ws)
            if end_txt:
                re_, _, j1 = find_seq(ee, ws, last=True, lo=i0 or 0) if i0 is not None else (0, None, None)
            else:
                re_, j1 = rs, find_seq(es, ws)[2]
            tried.append({"s1": round(s1), "s2": round(s2), "t": round(L[a1][0], 1), "wv_s": round(rs, 2), "wv_e": round(re_, 2)})
            ok = rs >= 0.55 and re_ >= 0.55 and i0 is not None and j1 is not None and j1 >= i0
            if ok:
                st = t0 + ws[i0][0] - float(pad[0]); en = t0 + ws[j1][1] + float(pad[-1])
                if en - st > cap and not (s1 >= 90 and s2 >= 90 and en - st <= 48.0): en = st + cap
                heard = " ".join(w[2] for w in ws if t0 + w[0] >= st - 0.05 and t0 + w[1] <= en + 0.05)
                return {"st": st, "en": en, "ws": [(t0 + a - st, t0 + b - st, w) for a, b, w in ws], "caption": sub_caption(L, a1, b2),
                        "cues": cue_times(L, a1, b2, st), "cue_st": st,
                        "tried": tried, "verified": True, "method": "subtitle+vocals", "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": heard[:300]}
            if unv is None and s1 >= 78 and s2 >= 78:
                st = max(0.0, L[a1][0] - float(pad[0])); en = L[b2][1] + float(pad[-1])
                if en - st > cap and not (s1 >= 90 and s2 >= 90 and en - st <= 48.0): en = st + cap
                unv = {"st": st, "en": en, "ws": [(t0 + a - st, t0 + b - st, w) for a, b, w in ws], "caption": sub_caption(L, a1, b2),
                       "cues": cue_times(L, a1, b2, st), "cue_st": st, "verified": False, "unverified": True, "method": "subtitle_only",
                       "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": " ".join(w[2] for w in ws)[:300]}
    if unv is not None:
        unv["tried"] = tried; return unv
    tm = transcript_match(src, start_txt, end_txt, ap, pad, cap)
    extra = {"tried": tried, "closest_start": closest_lines(L, start_txt, ap), "closest_end": closest_lines(L, end_txt, ap) if end_txt else None}
    if tm:
        tm.update(extra); return tm
    if S:   # fallback: start dialogue matched cleanly in subtitles even if end line was paraphrased
        S_best = sorted(S, key=lambda x: (-x[0], abs(L[x[1]][0] - ap) if ap is not None else 0))[0]
        if S_best[0] >= 80:
            a1, b2 = S_best[1], S_best[2]
            # BiBi Dec 17 (long speech fix): a long speech must not be cut to ~10 s -> run to the best end-line match after
            # the start (whole track), else keep the continuous speech run (gaps < 2.5 s) up to min(cap, 25 s)
            ends = [e for e in (E or []) if e[1] >= a1 and e[0] >= 72 and L[e[2]][1] - L[a1][0] <= max(cap + 4, 48.0)] if end_txt else []
            if ends:
                b2 = max(b2, max(ends, key=lambda e: (e[0], -e[1]))[2])
            elif not end_txt:
                lim = min(cap, 25.0)
                while b2 + 1 < len(L) and L[b2 + 1][1] - L[a1][0] <= lim and L[b2 + 1][0] - L[b2][1] < 2.5: b2 += 1
            # BiBi Dec 18: when the plan has an end line that was not found, do not keep adding the next
            # subtitle lines (up to 25 s). That pulled in dialogue and scenes the plan never asked for.
            st = max(0.0, L[a1][0] - float(pad[0])); en = L[b2][1] + float(pad[-1])
            if en - st > cap and not (ends and en - st <= 48.0): en = st + cap
            return {"st": st, "en": en, "ws": [], "caption": sub_caption(L, a1, b2), "cues": cue_times(L, a1, b2, st), "cue_st": st,
                    "verified": False, "unverified": True, "method": "subtitle_start_only",
                    "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": "", **extra}
    if ap is not None:
        fb_ = relaxed_or_fallback(src, start_txt, end_txt, ap, pad, cap)
        if fb_.get("st") is not None:
            fb_.update(extra); return fb_
    return {"verified": False, "npairs": len(pairs), **extra}

def _spoken_cue_text(txt):
    """Strip non-spoken SDH tags ([sighs], (laughs), music notes) when spoken words remain."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|♪[^♪]*♪|♪", " ", str(txt or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t if toks(t) else str(txt or "")


def ai_verify(src, L, s, hit, cap):
    """cut the AI-named real cue span and let the clip's own audio confirm the cue words (captions + timing come from
    that check). -> match dict (with m["ai"]) or None."""
    a1, b2 = int(hit["a1"]), int(hit["b2"])
    sub = L[a1:b2 + 1]
    if _esub_src(src) and sub:
        # BiBi Dec 21: Japanese audio + English soft subtitles -> the AI-named cue span of the file's OWN embedded
        # English track is used as it is (English whisper cannot confirm Japanese speech).
        m = esub_match_block(sub, sub[0][2], sub[-1][2] if b2 > a1 else None, float(sub[0][0]), s.get("pad") or [0.2, 0.35], cap)
        if m.get("verified") and m.get("st") is not None:
            m["ai"] = {"provider": hit["provider"], "cues": [a1, b2], "montage_sec": hit.get("montage_sec") or [],
                       "rescue": bool(hit.get("rescue")), "start_text": sub[0][2], "end_text": sub[-1][2]}
            return m
        log("AI:esub:x"); return None
    pad = s.get("pad") or [0.2, 0.35]
    st_txt = _spoken_cue_text(sub[0][2])
    en_txt = _spoken_cue_text(sub[-1][2]) if b2 > a1 else None
    try:
        m = match_block(src, sub, st_txt, en_txt, float(sub[0][0]), pad, cap)
    except Exception as e:
        log(f"AI:v:{type(e).__name__}"); return None
    if not (m.get("verified") and m.get("method") in ("subtitle+vocals", "vocals_transcript")) and len(sub) >= 3:
        # 1-2 word boundary cues can be misheard even when the full span matches the audio -> anchor with neighbour cue
        if len(toks(st_txt)) <= 2 or (en_txt and len(toks(en_txt)) <= 2):
            st2 = _spoken_cue_text(sub[0][2] + " " + sub[1][2]) if len(toks(st_txt)) <= 2 else st_txt
            en2 = _spoken_cue_text(sub[-2][2] + " " + sub[-1][2]) if (en_txt and len(toks(en_txt)) <= 2) else en_txt
            try:
                m2 = match_block(src, sub, st2, en2, float(sub[0][0]), pad, cap)
                if m2.get("verified") and m2.get("method") in ("subtitle+vocals", "vocals_transcript"):
                    m = m2
            except Exception as e:
                log(f"AI:v2:{type(e).__name__}")
    if not (m.get("verified") and m.get("method") in ("subtitle+vocals", "vocals_transcript")):
        # subtitle file from another release can sit a little early / late: look for the cue words in the audio nearby
        try:
            tm = transcript_match(src, st_txt, en_txt, float(sub[0][0]), pad, cap, radii=(30, 90))
            if tm: m = tm; log("AI:off")
        except Exception as e:
            log(f"AI:o:{type(e).__name__}")
    if m.get("verified") and m.get("method") in ("subtitle+vocals", "vocals_transcript") and m.get("st") is not None:
        m["ai"] = {"provider": hit["provider"], "cues": [a1, b2], "montage_sec": hit.get("montage_sec") or [],
                   "rescue": bool(hit.get("rescue")), "start_text": st_txt, "end_text": en_txt or st_txt}
        return m
    log("AI:noaudio"); return None

WCUE_STEP = 60.0
WCUE_RINGS = (480.0, 1200.0)       # +-8 min around the planned time first, then +-20 min
_WCH = {}

def whisper_cues(src, ap, radius, model="base.en", words=None):
    """BiBi Dec 21 layer 4 (no subtitle anywhere, or subtitle script disagrees with spoken English dub): fast speech
    recognition of the raw audio around the planned time -> timed cue lines [(start, end, text)] (absolute seconds),
    in cached 60 s chunks. These cues go to the same AI scene finder as a real subtitle; the cut is then confirmed on
    the vocals stem like any subtitle match."""
    if words is None and not str(src).startswith("http") and not os.path.exists(str(src)):
        return []
    words = words or (lambda s_, a_, d_: words_of(pcm(s_, a_, d_), model, True))
    lo = max(0.0, float(ap) - radius); hi = float(ap) + radius
    ws = []
    for c in range(int(lo // WCUE_STEP), int(hi // WCUE_STEP) + 1):
        key_ = (src, c, model)
        if key_ not in _WCH:
            t0 = c * WCUE_STEP
            try:
                got = words(src, max(0.0, t0 - 1.0), WCUE_STEP + 2.0)
                _WCH[key_] = [(max(0.0, t0 - 1.0) + a, max(0.0, t0 - 1.0) + b, w) for a, b, w in got
                              if t0 <= max(0.0, t0 - 1.0) + a < t0 + WCUE_STEP]
            except Exception as e:
                log(f"WC:x:{type(e).__name__}"); _WCH[key_] = []
        ws += _WCH[key_]
    ws.sort(key=lambda w: w[0])
    cues, cur = [], []
    for a, b, w in ws:
        raw = str(getattr(w, "raw", "") or w)
        if cur and (a - cur[-1][1] > 0.8 or len(cur) >= 12):
            cues.append((cur[0][0], cur[-1][1], " ".join(x[2] for x in cur))); cur = []
        cur.append((a, b, raw))
        if raw.endswith((".", "?", "!")) and len(cur) >= 3:
            cues.append((cur[0][0], cur[-1][1], " ".join(x[2] for x in cur))); cur = []
    if cur: cues.append((cur[0][0], cur[-1][1], " ".join(x[2] for x in cur)))
    log(f"WC:{len(cues)}")
    return cues

def _avoid_for_cues(L_old, avoid, L_new):
    """Map avoided cue-index ranges from L_old into overlapping cue-index ranges of L_new."""
    if not L_old or not avoid or not L_new:
        return []
    out = []
    for a, b in avoid:
        try:
            a, b = int(a), int(b)
            if 0 <= a <= b < len(L_old):
                t0, t1 = float(L_old[a][0]), float(L_old[b][1])
                ov = [i for i, c in enumerate(L_new) if float(c[1]) > t0 and float(c[0]) < t1]
                if ov:
                    out.append((ov[0], ov[-1]))
        except Exception:
            continue
    return out

def _ai_whisper_block(src, s, center, cap, AISF, rings=WCUE_RINGS):
    """Search speech-recognition cues of the file's own English audio around center with the AI scene finder."""
    if center is None:
        return None
    for rad in rings:
        Lw = whisper_cues(src, center, rad)
        if not Lw:
            continue
        hit = AISF.find_dialogue_in_subtitles(s["dialogue_start_text"], s.get("dialogue_end_text"), Lw, cap,
                                              approx=s.get("approx_time"))
        m = ai_verify(src, Lw, s, hit, cap) if hit else None
        if m:
            m["ai"]["origin"] = "whisper"; log("AI:use:wc"); return m
    return None

def plan_time_block(src, L, ap, pad, cap, esub=False):
    """Every matcher failed but the plan gives this scene a time: cut the planned scene AT that time.
    The edges snap to the speech (or, for embedded-subtitle audio, subtitle cue) edges of the speech that is at
    that time, within the clip length limit. Nothing is searched away from the plan time and no other line is
    picked. Captions are the words actually spoken inside the cut. -> match dict."""
    def _plain():
        # no speech / cue edge at the plan time: cut straight from the plan time, captions from the cut's own audio
        st = max(0.0, float(ap))
        cp = max(2.0, float(cap))
        log("M:plantime:plain")
        return {"st": st, "en": st + cp, "ws": [], "caption": [], "cues": [], "cue_st": st, "ws_st": st,
                "verified": True, "unverified": False, "method": "plan_time", "matched": "", "heard": ""}
    try:
        ap = float(ap)
        cap = max(2.0, float(cap))
        pad = list(pad or [LEAD_PAD, HOLD_DEF])
        lead, hold = float(pad[0]), float(pad[-1])
        if esub:
            cues = [(float(a), float(b), str(t)) for a, b, t in (L or []) if str(t).strip()]
            if not cues:
                return _plain()
            inside = [i for i, c in enumerate(cues) if c[0] - 0.5 <= ap <= c[1] + 0.5]
            if inside:
                i0 = inside[0]
            else:
                nxt = [i for i, c in enumerate(cues) if c[0] >= ap]
                prv = [i for i, c in enumerate(cues) if c[1] < ap]
                if nxt and cues[nxt[0]][0] - ap <= 3.0:
                    i0 = nxt[0]
                elif prv and ap - cues[prv[0]][1] <= 3.0:
                    i0 = prv[0]
                else:
                    return _plain()
            # walk back to the start of this cue's sentence only across a tiny gap
            while i0 > 0 and cues[i0][0] - cues[i0 - 1][1] <= 0.3 and ap - cues[i0 - 1][0] <= 3.0                     and not cues[i0 - 1][2].rstrip().endswith((".", "?", "!")):
                i0 -= 1
            j1 = i0
            lim = cap - lead - hold
            while j1 + 1 < len(cues) and cues[j1 + 1][0] - cues[j1][1] <= 1.5                     and cues[j1 + 1][1] - cues[i0][0] <= lim:
                j1 += 1
                if cues[j1][2].rstrip().endswith((".", "?", "!")) and cues[j1][1] - cues[i0][0] >= 6.0:
                    break
            st = max(0.0, cues[i0][0] - lead)
            en = cues[j1][1] + hold
            if en - st > cap:
                en = st + cap
            caps = [w for i in range(i0, j1 + 1) for w in cues[i][2].split()]
            log("M:plantime")
            return {"st": st, "en": en, "ws": [], "caption": caps, "cues": [], "cue_st": st, "ws_st": st,
                    "verified": True, "unverified": False, "method": "plan_time",
                    "matched": " ".join(caps)[:300], "heard": ""}
        t0 = max(0.0, ap - 8.0)
        ws = sorted(((float(a), float(b), w) for a, b, w in (vwords(src, t0, ap + cap + 8.0) or [])),
                    key=lambda w: w[0])
        if not ws:
            return _plain()
        idx = [i for i, w in enumerate(ws) if w[0] - 0.3 <= ap <= w[1] + 0.3]
        if idx:
            i0 = idx[0]
        else:
            nxt = [i for i, w in enumerate(ws) if w[0] >= ap]
            prv = [i for i, w in enumerate(ws) if w[1] < ap]
            if nxt and ws[nxt[0]][0] - ap <= 3.0:
                i0 = nxt[0]
            elif prv and ap - ws[prv[0]][1] <= 3.0:
                i0 = prv[0]
            else:
                return _plain()
        raw = lambda w: str(getattr(w[2], "raw", "") or w[2]).rstrip()
        # start edge: back to the start of the sentence being spoken at the plan time
        while i0 > 0:
            if ws[i0][0] - ws[i0 - 1][1] > 0.6 or raw(ws[i0 - 1]).endswith((".", "?", "!")):
                break
            if ap - ws[i0 - 1][0] > 6.0:
                break
            i0 -= 1
        # end edge: forward through continuous speech to a sentence end / pause, within the clip limit
        lim = cap - lead - hold
        hi = i0
        while hi + 1 < len(ws) and ws[hi + 1][1] - ws[i0][0] <= lim:
            hi += 1
        j1, last_sent = hi, None
        for q in range(i0, hi):
            gap = ws[q + 1][0] - ws[q][1]
            spoken = ws[q][1] - ws[i0][0]
            if gap >= 1.5 and spoken >= 4.0:
                j1 = q; break
            if (raw(ws[q]).endswith((".", "?", "!")) or gap >= 0.5) and spoken >= 8.0:
                j1 = q; break
        else:
            if raw(ws[hi]).endswith((".", "?", "!")):
                j1 = hi
        st = max(0.0, ws[i0][0] - lead)
        en = ws[j1][1] + hold
        if en - st > cap:
            en = st + cap
        seg = [(a - st, b - st, w) for a, b, w in ws[i0:j1 + 1] if b - st <= en - st + 0.05]
        raws = [str(getattr(w, "raw", "") or w).strip() for _, _, w in seg]
        log("M:plantime")
        return {"st": st, "en": en, "ws": seg, "caption": raws, "cues": [], "cue_st": st, "ws_st": st,
                "verified": True, "unverified": False, "method": "plan_time",
                "matched": " ".join(raws)[:300], "heard": " ".join(raws)[:300]}
    except Exception as e:
        note(stage="plan_time", err=type(e).__name__)
        return _plain()


def ai_rescue(src, L, s, cap, plan, avoid, ap=None):
    """BiBi Dec 21: the planned quote is nowhere in the film -> the film's strongest 15-22 s dialogue moment instead
    of failing the edit (still audio-confirmed, still exact lip-synced captions). If an external subtitle script
    disagrees with the spoken English track (e.g. dub vs translated sub), falls back to speech-recognition cues of
    the file's own English audio."""
    try:
        import ai_scene_finder as AISF
        if AISF.bypass(plan):
            return None
        mood = " ".join(str(x) for x in ((plan.get("top_hook") or {}).get("text"), (plan.get("song") or {}).get("name")) if x)
        hint = (s["dialogue_start_text"] + " ... " + (s.get("dialogue_end_text") or ""))[:200]
        rcap = max(cap, 24.0)
        hit = None
        if L:
            hit = AISF.rescue_span(L, rcap, mood=mood[:200], hint=hint, avoid=avoid)
            m = ai_verify(src, L, s, hit, rcap) if hit else None
            if m:
                log("AI:rescue:use"); return m
        if not _esub_src(src) and AISF.keys()["gemini"]:
            center = (float(ap) if ap is not None else
                      (float(hit["st"]) if (hit and hit.get("st") is not None) else
                       ((float(L[0][0]) + float(L[-1][1])) / 2.0 if L else None)))
            Lw = whisper_cues(src, center, WCUE_RINGS[-1]) if center is not None else []
            if Lw:
                avoid_w = _avoid_for_cues(L, avoid, Lw) if L else list(avoid or [])
                for _ in range(2):
                    hit_w = AISF.rescue_span(Lw, rcap, mood=mood[:200], hint=hint, avoid=avoid_w)
                    if not hit_w:
                        break
                    m_w = ai_verify(src, Lw, s, hit_w, rcap)
                    if m_w:
                        m_w["ai"]["origin"] = "whisper"; log("AI:rescue:use:wc"); return m_w
                    avoid_w.append((int(hit_w["a1"]), int(hit_w["b2"])))
    except Exception as e:
        log(f"AI:r:{type(e).__name__}"); return None
    return None

def ai_block(src, L, s, ap, cap, plan):
    """BiBi Dec 21: the AI scene finder names the planned passage in the REAL subtitle cues (whole film, any wording
    drift). That cue span is then cut and checked exactly like a subtitle match: the clip's own audio must say the
    cue words (whisper on the vocals stem), and the caption words + timing come from that same check. If the
    subtitle script disagrees with the file's spoken English track (e.g. dub vs translated sub, or large release
    offset), falls back to speech-recognition cues of the file's own English audio around the matched spot. Anything
    else (no keys, limits hit, wrong / made-up answer, audio does not agree) -> None, and the normal no-API
    whole-film matcher runs. Exact-copy and scene/song-only plans never get here."""
    try:
        import ai_scene_finder as AISF
        if AISF.bypass(plan) or not AISF.enabled():
            return None
        if not L:       # layer 4: no subtitle anywhere -> speech-recognition cues around the planned time go to the AI
            return _ai_whisper_block(src, s, ap, cap, AISF, WCUE_RINGS)
        hit = AISF.find_span(s["dialogue_start_text"], s.get("dialogue_end_text"), L, cap,
                             approx=s.get("approx_time"))
    except Exception as e:
        log(f"AI:x:{type(e).__name__}"); return None
    if not hit:
        return None
    m = ai_verify(src, L, s, hit, cap)
    if m:
        log("AI:use"); return m
    if not _esub_src(src):
        try:
            c_hit = float(hit["st"]) if hit.get("st") is not None else ap
            m = _ai_whisper_block(src, s, c_hit, cap, AISF, rings=(180.0, 480.0))
            if m:
                return m
            if ap is not None and (c_hit is None or abs(float(ap) - c_hit) > 360.0):
                m = _ai_whisper_block(src, s, float(ap), cap, AISF, rings=(180.0,))
                if m:
                    return m
        except Exception as e:
            log(f"AI:wc:{type(e).__name__}")
    return None

def frame_jpg(src, t, out, w=320):
    """one small JPEG frame of the source at t (never the video itself) -> out, or None."""
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, float(t)):.2f}", "-i", src, "-frames:v", "1",
                        "-vf", f"scale={w}:-2", "-q:v", "6", out], capture_output=True, timeout=45)
        return out if os.path.exists(out) and os.path.getsize(out) > 500 else None
    except Exception:
        return None

CUT_MIN_SEC = 4.0

def cut_caption_lines(m, d):
    """timed caption lines of a cut, clip-relative and clamped inside [0, d] -> [(t0, t1, text)]"""
    ws = [(float(a), float(b), str(getattr(w, "raw", "") or w)) for a, b, w in (m.get("ws") or [])]
    if not ws and m.get("cues"):
        ws = [(float(a), float(b), str(w)) for a, b, w in m["cues"]]
    ws = [(max(0.0, a), min(d, b), w) for a, b, w in ws if b > 0 and a < d]
    lines, cur = [], []
    for a, b, w in ws:
        if cur and (a - cur[-1][1] > 0.7 or len(cur) >= 8):
            lines.append((cur[0][0], cur[-1][1], " ".join(x[2] for x in cur))); cur = []
        cur.append((a, b, w))
    if cur: lines.append((cur[0][0], cur[-1][1], " ".join(x[2] for x in cur)))
    return lines

def gemini_cut_qa(src, m, s, plan, extract=frame_jpg, check=None):
    """BiBi Dec 21: after a dialogue clip is cut + aligned, Gemini looks at 4 frames (start, 33 %, 66 %, end) and the
    timed caption lines once. Small edge fixes (<= 1.5 s each) are applied (the clip never gets shorter than 4 s and
    captions are re-timed from the cut's own audio later, so they always stay inside it). A confident 'wrong scene /
    credits' answer is returned as flagged so the caller can try another candidate. No answer -> clip unchanged."""
    import ai_scene_finder as AISF
    if (plan or {}).get("exact_cuts") or not AISF.keys()["gemini"] or m.get("st") is None:
        return None
    check = check or AISF.verify_dialogue_cut_with_gemini
    st, en = float(m["st"]), float(m["en"]); d = en - st
    if d <= 0: return None
    paths = []
    for n, f in enumerate((0.04, 0.33, 0.66, 0.96)):
        paths.append((n, extract(src, st + d * f, os.path.join(WORK, f"cq{n}.jpg"))))
    lines = cut_caption_lines(m, d)
    exp = (s.get("dialogue_start_text", "") + " ... " + (s.get("dialogue_end_text") or ""))[:300]
    try:
        res = check([(n, p) for n, p in paths if p], lines, exp, d, sheet_path=os.path.join(WORK, "cq_sheet.jpg"))
    except Exception as e:
        log(f"CQ:x:{type(e).__name__}"); res = None
    for _n, p in paths:
        try:
            if p: os.remove(p)
        except Exception:
            pass
    if not res: return None
    out = {"ok": bool(res["ok"]), "conf": res["confidence"], "trim": [0.0, 0.0]}   # free-text reason never stored (may name the film)
    if not res["ok"] and res["confidence"] >= AISF.CUT_FLAG_CONF:
        out["flagged"] = True; log("CQ:flag"); return out
    ds, de = float(res["trim_start_delta"]), float(res["trim_end_delta"])
    ns, ne = max(0.0, st + ds), en + de
    if ne - ns >= CUT_MIN_SEC and (abs(ds) >= 0.05 or abs(de) >= 0.05):
        shift = ns - st
        m["st"], m["en"] = ns, ne
        if m.get("ws"):           # keep the matched words measured from the new start, inside the new clip
            m["ws"] = [(a - shift, b - shift, w) for a, b, w in m["ws"] if a - shift >= 0 and b - shift <= ne - ns + 0.05]
        if m.get("cues"):
            m["cues"] = [(max(0.0, a - shift), min(ne - ns, b - shift), w) for a, b, w in m["cues"] if b - shift > 0 and a - shift < ne - ns]
        if "ws_st" in m: m["ws_st"] = ns
        out["trim"] = [round(ns - st, 2), round(ne - en, 2)]; log("CQ:trim")
    return out

def credit_card_frame(rgb):
    """True for end-credit drawings, title cards and credit transitions: an almost colourless picture whose
    colour never rises above a faint tint (flat drawn backgrounds with thin credit text, silhouettes fading to
    credits). Real footage keeps coloured pixels even when it is dark or muted. rgb: HxWx3 array."""
    try:
        a = np.asarray(rgb, dtype=np.float32)
        if a.ndim != 3 or a.shape[2] < 3 or a.size == 0:
            return False
        sat = a[..., :3].max(axis=2) - a[..., :3].min(axis=2)
        if float(sat.mean()) >= 9.5:
            return False
        if float((sat > 35.0).mean()) < 0.01:
            return True
        # credit text adds a few tinted pixels: still a credit drawing when one flat background colour dominates
        med = np.median(a[..., :3].reshape(-1, 3), axis=0)
        near = float((np.abs(a[..., :3] - med).max(axis=2) < 28.0).mean())
        return bool(near >= 0.5 and float((sat > 35.0).mean()) < 0.06)
    except Exception:
        return False


def shot_credit_card(src_p, t, d, extract=None):
    """Check frames across the shot [t, t + d] of a source file for credit drawings / title cards."""
    try:
        d = max(0.2, float(d))
        n_ = 4
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, float(t)):.2f}", "-i", src_p, "-t", f"{d:.2f}",
                              "-vf", f"fps={n_ / d:.3f},scale=160:90", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, timeout=30).stdout
        nf = len(raw) // (160 * 90 * 3)
        if nf < 1:
            return False
        arr = np.frombuffer(raw[:nf * 160 * 90 * 3], np.uint8).reshape(nf, 90, 160, 3)
        rect = _flat_bar_rows(arr)
        if rect:
            arr = arr[:, rect[0]:rect[1], :, :]
        return any(credit_card_frame(arr[i]) for i in range(nf))
    except Exception:
        return False


def _flat_bar_rows(arr):
    """Rows of the picture inside letterbox bars of a source file (bars are flat across the sampled frames).
    -> (first row, last row + 1) or None when there are no bars."""
    try:
        g = np.asarray(arr, dtype=np.float32).mean(axis=3)
        rs = g.std(axis=2).max(axis=0)            # per row: highest variation across the sampled frames
        live = np.where(rs > 6.0)[0]
        if not len(live):
            return None
        y0, y1 = int(live[0]), int(live[-1]) + 1
        h = g.shape[1]
        if y1 - y0 < h * 0.5 or y1 - y0 >= h - 3:
            return None
        return y0, y1
    except Exception:
        return None


def montage_credits_in_render(path, t0, t1, box=None, canvas=(2160, 3840), samples_per_sec=3.0):
    """Final check: frames of the rendered montage [t0, t1] (seconds in the output). box = [bx, by, bw, bh] of the
    picture on the canvas (landscape box); only the picture area is checked, never the blurred bars or the hook.
    -> number of sampled frames that are credit drawings / title cards, or None when frames cannot be read."""
    try:
        if t0 is None or t1 is None or float(t1) - float(t0) < 0.3:
            return 0
        pr = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "stream=width,height", "-of", "json", path], text=True, timeout=30))
        W, H = int(pr["streams"][0]["width"]), int(pr["streams"][0]["height"])
        vf = ""
        if box:
            sx, sy = W / float(canvas[0]), H / float(canvas[1])
            bx, by, bw, bh = [int(round(v * s)) for v, s in zip(box, (sx, sy, sx, sy))]
            bx, by = max(0, bx), max(0, by); bw, bh = min(bw, W - bx), min(bh, H - by)
            if bw >= 16 and bh >= 16:
                # inner 90% of the picture: keeps the corner logo out
                iw, ih = int(bw * 0.9) // 2 * 2, int(bh * 0.9) // 2 * 2
                vf = f"crop={iw}:{ih}:{bx + (bw - iw) // 2}:{by + (bh - ih) // 2},"
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{float(t0) + 0.1:.2f}", "-i", path, "-t", f"{float(t1) - float(t0) - 0.15:.2f}",
                              "-vf", vf + f"fps={samples_per_sec},scale=160:90", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, timeout=120).stdout
        nf = len(raw) // (160 * 90 * 3)
        if nf < 1:
            return None
        arr = np.frombuffer(raw[:nf * 160 * 90 * 3], np.uint8).reshape(nf, 90, 160, 3)
        return sum(1 for i in range(nf) if credit_card_frame(arr[i]))
    except Exception:
        return None


# BiBi Dec 21: montage lock. When the plan's montage shots sit together in ONE scene, every montage shot (planned or
# filler) must come from that scene: planned shots stay unless they are truly unusable (black / blank / credits) or
# repeat footage already used; extra shots needed for the beat grid are picked inside the same scene window only.
LOCK_SPAN = 900.0        # planned montage shots spread over at most this many seconds = one scene (locked)
LOCK_BEFORE = 45.0       # scene window: seconds before the scene start
LOCK_AFTER = 60.0        # scene window: seconds after the scene end
LOCK_EXPAND = 120.0      # modest expansion (each side) only if the tight window has no usable spot left
LOCK_GAP = 0.3           # locked montage shots only need to not overlap / touch used footage (no repeats)


def montage_lock_window(planned, dlg_iv=(), safe=None):
    """planned: [(src key, sec)] montage shots written in the plan. dlg_iv: [(src key, start, end)] dialogue clips.
    -> (src key, lo, hi, wide_lo, wide_hi) when the planned shots form one scene, else None (spread montage: unchanged)."""
    pts = [(k, float(t)) for k, t in planned or []]
    if not pts:
        return None
    keys_ = {k for k, _ in pts}
    if len(keys_) != 1:
        return None
    k0 = pts[0][0]
    ts = [t for _, t in pts]
    if max(ts) - min(ts) > LOCK_SPAN:
        return None
    lo, hi = min(ts), max(ts)
    for kk, a, b in dlg_iv or ():
        if kk == k0 and float(b) >= lo - LOCK_EXPAND and float(a) <= hi + LOCK_EXPAND:   # dialogue of the same scene
            lo, hi = min(lo, float(a)), max(hi, float(b))
    w = (k0, lo - LOCK_BEFORE, hi + LOCK_AFTER, lo - LOCK_EXPAND, hi + LOCK_EXPAND)
    if safe:
        s_lo, s_hi = safe
        w = (k0, max(w[1], s_lo), min(w[2], s_hi), max(w[3], s_lo), min(w[4], s_hi))
    return w


def montage_relock(planned, vetted, win):
    """Locked scene: the plan's own shots (plan order) first, then vision extras that lie inside the wide scene
    window (vision ranking kept). Distant extras are dropped."""
    if not win:
        return vetted
    k0, _lo, _hi, wlo, whi = win
    pk = {(k, round(float(t), 2)) for k, t in planned}
    out = [(k, float(t)) for k, t in planned]
    for k, t in vetted or []:
        if (k, round(float(t), 2)) in pk:
            continue
        if k == k0 and wlo <= float(t) <= whi and all(not (kk == k and abs(float(t) - tt) < 1.0) for kk, tt in out):
            out.append((k, float(t)))
    return out


def spot_is_black(src_p, t, d):
    """True only when the spot [t, t + d] is black / blank footage. Credit text is deliberately NOT judged here:
    this is the last-resort check for a montage beat that has no clean replacement, so the beat is still cut and
    the later Gemini pre-join and post-render reviews decide whether it needs replacing."""
    try:
        d = max(0.2, float(d))
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, float(t)):.2f}", "-i", src_p, "-t", f"{d:.2f}",
                              "-vf", "fps=3,scale=160:90,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, timeout=20).stdout
        nf = len(raw) // (160 * 90)
        if nf < 1:
            return True
        arr = np.frombuffer(raw[:nf * 160 * 90], np.uint8).reshape(nf, 90, 160).astype(np.float32)
        # any black / blank frame inside the spot makes it unusable (a beat must not run into a black gap)
        fm = arr.mean(axis=(1, 2)); fs = arr.std(axis=(1, 2))
        return bool(((fm < 18.0) | (fs < 6.0)).any())
    except Exception:
        return False


def nearest_nonblack_before(k, d, ref_t, lock_win, used_iv, safe_fn, src_len_fn, srcs,
                           black_check=None, step=1.0, lookback=420.0, gap=LOCK_GAP):
    """Last resort for a montage beat whose credit shot has no clean replacement: the nearest unused, non-black
    footage from the same scene BEFORE `ref_t` (the credit spot), even if the local credit detector is unsure about it.
    Never returns None while the source has any room, so the beat is always cut (never skipped, edit never cancelled).
    Order: unused + non-black before ref -> unused + non-black anywhere in the scene -> non-black before ref (may touch
    used footage) -> ref itself clamped inside the source."""
    black_check = black_check or spot_is_black
    d = max(0.2, float(d))
    try:
        dur_k = float(src_len_fn(srcs[k]))
    except Exception:
        dur_k = 3600.0
    ref = float(ref_t) if ref_t is not None else 0.0
    hi_lim = max(0.0, dur_k - d - 0.1)
    ref = min(max(0.0, ref), hi_lim)
    if lock_win and lock_win[0] == k:
        lo_scene = max(0.0, float(lock_win[3]))
        hi_scene = min(hi_lim, float(lock_win[4]) - d)
    else:
        try:
            s_lo, s_hi = safe_fn(k)
        except Exception:
            s_lo, s_hi = 0.0, dur_k
        lo_scene = max(0.0, float(s_lo))
        hi_scene = min(hi_lim, float(s_hi) - d)
    lo_scene = min(lo_scene, max(0.0, ref - lookback))
    lo_back = max(lo_scene, ref - lookback)

    def _unused(c, g):
        return not any(kk == k and c < b + g and c + d > a - g for kk, a, b in used_iv)

    def _scan(cands, need_unused, g):
        for c in cands:
            c = round(float(c), 2)
            if c < 0.0 or c > hi_lim:
                continue
            if need_unused and not _unused(c, g):
                continue
            try:
                if black_check(srcs[k], c, d):
                    continue
            except Exception:
                pass
            return c
        return None

    back = []
    t = ref - max(step, 0.5)
    while t >= lo_back - 1e-6:
        back.append(t); t -= step
    got = _scan(back, True, gap)
    if got is None:
        # anywhere else in the same scene, closest to ref first (still prefer before the credits)
        rest = []
        t = lo_scene
        while t <= hi_scene + 1e-6:
            rest.append(t); t += step
        rest = [c for c in rest if all(abs(c - b) > 1e-6 for b in back)]
        rest.sort(key=lambda c: (abs(c - ref), c > ref))
        got = _scan(rest, True, gap)
    if got is None:
        got = _scan(back, True, 0.0)          # allow touching used footage, still no overlap-free requirement beyond it
    if got is None:
        got = _scan(back, False, 0.0)         # non-black footage before the credits even if already used
    if got is None:
        got = round(ref, 2)                   # nothing better: keep the beat, later Gemini review may replace it
    return got


def montage_local_pick(k, d, win, used, anchor=None, ok=None, gap=LOCK_GAP, step=1.5):
    """Next usable montage spot inside the locked scene window, closest to `anchor` (a planned shot / the scene)
    first; the tight window is tried before the modestly expanded one. used: [(src key, start, end)].
    ok(t) -> False for a truly unusable spot (black / blank / credits). -> second or None."""
    if not win:
        return None
    k0, lo, hi, wlo, whi = win
    if k != k0:
        return None
    if anchor is None:
        anchor = (lo + hi) / 2.0
    for a_, b_ in ((lo, hi), (wlo, whi)):
        cands, t = [], a_
        while t <= b_ - d + 1e-6:
            cands.append(round(t, 2)); t += step
        cands.sort(key=lambda x: abs(x - anchor))
        for c in cands:
            if any(kk == k and c < b + gap and c + d > a - gap for kk, a, b in used):
                continue
            if ok is not None and not ok(c):
                continue
            return c
    return None


def vision_vet_moments(plan, srcs, moments, needed, safe, free, explicit=False, extract=frame_jpg, vet=None, mid=1.2,
                       ref=None, lock_win=None):
    """BiBi Dec 21: montage / scene-only shots are checked by Gemini vision on ONE contact sheet of small frames
    (credits, title cards, logos, burned-in text, black / blurry frames and extreme close-ups are dropped; clean
    wide / medium shots ranked). More candidates than needed (planned shots first, then nearby spots), at most 16.
    Planned shots that pass keep their plan order; dropped ones are replaced by the best ranked extra shots.
    Exact reference copies never get here. Any problem -> the planned moments are returned unchanged.
    BiBi Dec 21 (2): the plan's own shots stay unless they are junk (also boring empty B-roll: taps, rain, walls ...).
    ref=(src key, second): middle of the edit's dialogue clip -> one blue REF tile so Gemini knows the main character
    and ranks shots of that character in action highest. Scene-only edits have no dialogue clip -> no REF."""
    import ai_scene_finder as AISF
    if not moments or (plan or {}).get("exact_cuts") or not AISF.keys()["gemini"] or os.environ.get("VISION_VET", "1") == "0":
        return moments
    vet = vet or AISF.vet_candidate_clips_with_vision
    want = min(AISF.VISION_MAX, max(len(moments) + 2, int(round(max(needed, len(moments)) * 1.6))))
    cands = [(k, float(t), n) for n, (k, t) in enumerate(moments)][:AISF.VISION_MAX]
    if lock_win is None and not explicit:
        _ref_iv = [(ref[0], max(0.0, float(ref[1]) - 15.0), float(ref[1]) + 15.0)] if ref else ()
        lock_win = montage_lock_window(moments, _ref_iv)
    if lock_win:
        lk, l_lo, l_hi, lw_lo, lw_hi = lock_win
        anchor_lo = min([float(t) for kk, t in moments if kk == lk] or [l_lo])
        for off in (-12.0, -24.0, -38.0, -55.0, -75.0, -100.0, -130.0, 12.0, 26.0, 42.0):
            if len(cands) >= want: break
            t2 = max(0.0, anchor_lo + off)
            if not (max(0.0, lw_lo) <= t2 <= lw_hi - 2.0): continue
            if not free(lk, t2, 2.0): continue
            if any(kk == lk and abs(t2 - tt) < 6.0 for kk, tt, _ in cands): continue
            cands.append((lk, t2, None))
    for off in (28.0, -28.0, 55.0, -55.0, 90.0, -90.0):
        for k, t in moments:
            if len(cands) >= want: break
            lo, hi = safe(k); t2 = float(t) + off
            if not (lo <= t2 <= hi - 3.0) or not free(k, t2, 2.5): continue
            if any(kk == k and abs(t2 - tt) < 12.0 for kk, tt, _ in cands): continue
            cands.append((k, t2, None))
    from concurrent.futures import ThreadPoolExecutor
    def grab(i):
        k, t, _ = cands[i]
        return extract(srcs[k], t + mid, os.path.join(WORK, f"vv{i}.jpg"))
    with ThreadPoolExecutor(max_workers=4) as ex:
        paths = list(ex.map(grab, range(len(cands))))
    frames = [(i, p) for i, p in enumerate(paths) if p]
    ref_p = None
    if ref:
        try:
            ref_p = extract(srcs[ref[0]], float(ref[1]), os.path.join(WORK, "vv_ref.jpg"))
        except Exception as e:
            log(f"VV:ref:{type(e).__name__}"); ref_p = None
    ctx = " ".join(str(x) for x in ((plan.get("top_hook") or {}).get("text"), (plan.get("song") or {}).get("name")) if x)[:200]
    kw = {"ref_frame": ref_p} if ref_p else {}
    res = vet(frames, ctx, sheet_path=os.path.join(WORK, "vv_sheet.jpg"), **kw)
    for p in paths + [ref_p]:
        try:
            if p: os.remove(p)
        except Exception:
            pass
    if not res:
        log("VV:keep"); return moments
    rej = set(res["reject"])
    extras = [cands[i] for i in res["ranked"] if cands[i][2] is None and i not in rej]
    QA["vision"] = {"cands": len(cands), "sheet": len(frames), "reject": len(rej), "model": res.get("model")}
    # BiBi Dec 21: compact list of dropped shots for the encrypted QA report (seconds only, never names or AI text)
    QA["vision_rejected"] = rejected = []
    if explicit:        # planned shot list with planned lengths: swap only the rejected shots, keep the order
        out = list(moments)
        for n in range(len(moments)):
            if n in rej:
                rec = {"sec": round(float(moments[n][1]), 1), "replaced_by": None}
                if extras:
                    k, t, _ = extras.pop(0); out[n] = (k, t); rec["replaced_by"] = round(float(t), 1)
                rejected.append(rec)
        log(f"VV:swap:{sum(1 for n in range(len(moments)) if n in rej)}")
        QA["vision"]["rejected"] = len(rejected)
        return out
    keep = [(k, t) for k, t, n in cands if n is not None and n not in rej]
    fill = [(k, t) for k, t, _ in extras][:max(0, max(needed, len(moments)) - len(keep))]
    planned_out = [t for k, t, n in cands if n is not None and n in rej]
    for i, t in enumerate(planned_out):
        rejected.append({"sec": round(float(t), 1), "replaced_by": round(float(fill[i][1]), 1) if i < len(fill) else None})
    keep += fill
    QA["vision"]["rejected"] = len(rejected)
    log(f"VV:use:{len(keep)}")
    return keep or moments


def extract_shot_strip(src, t, d, out, w=320, crop_box=None, canvas=(2160, 3840), extract=None):
    """Extract 3 frames (start / mid / end) of [t, t + d] and combine them into one strip JPEG at out.
    When crop_box=[bx, by, bw, bh] is given (canvas pixels), only the picture box is extracted."""
    import ai_scene_finder as AISF
    d = max(0.2, float(d))
    ts_ = [max(0.0, float(t) + d * f) for f in (0.15, 0.50, 0.85)]
    if extract is not None:
        pts = []
        for idx, ti in enumerate(ts_):
            p = f"{out}.{idx}.jpg"
            r = extract(src, ti, p)
            if r and os.path.exists(r):
                pts.append(r)
        res = AISF.make_shot_strip(pts, out) if pts else None
        for p in pts:
            try: os.remove(p)
            except Exception: pass
        return res
    vf = f"scale={w}:-2"
    if crop_box and len(crop_box) == 4:
        try:
            pr = json.loads(subprocess.check_output(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", src],
                text=True, timeout=15))
            vw = int(pr["streams"][0]["width"]); vh = int(pr["streams"][0]["height"])
            sx, sy = vw / float(canvas[0]), vh / float(canvas[1])
            cx = max(0, int(round(crop_box[0] * sx))); cy = max(0, int(round(crop_box[1] * sy)))
            cw = max(16, min(vw - cx, int(round(crop_box[2] * sx))))
            ch = max(16, min(vh - cy, int(round(crop_box[3] * sy))))
            vf = f"crop={cw}:{ch}:{cx}:{cy},scale={w}:-2"
        except Exception:
            pass
    pts = []
    for idx, ti in enumerate(ts_):
        p = f"{out}.{idx}.jpg"
        try:
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ti:.2f}", "-i", src,
                                "-frames:v", "1", "-vf", vf, "-q:v", "5", p],
                               capture_output=True, timeout=20)
            if r.returncode == 0 and os.path.exists(p) and os.path.getsize(p) > 200:
                pts.append(p)
        except Exception:
            pass
    res = AISF.make_shot_strip(pts, out) if pts else None
    for p in pts:
        try: os.remove(p)
        except Exception: pass
    return res


def plan_summary_for_vision(plan):
    """Short plan intent string for Gemini vision checks (never printed to public logs)."""
    plan = plan or {}
    parts = []
    hk = (plan.get("top_hook") or {}).get("text") or (plan.get("layout") or {}).get("top_bar_text")
    if hk: parts.append(str(hk))
    mood = (plan.get("audio") or {}).get("song_mood") or (plan.get("song") or {}).get("name")
    if mood: parts.append(str(mood))
    tl = plan.get("timeline") or []
    n_dlg = sum(1 for b in tl if isinstance(b, dict) and b.get("type") == "dialogue_clip")
    n_mon = sum(1 for b in tl if isinstance(b, dict) and b.get("type") == "beat_montage")
    if n_dlg or n_mon:
        parts.append(f"{n_dlg} dialogue, {n_mon} montage")
    return " | ".join(parts)[:220] or "cinematic edit"


def collect_montage_replacements(k, d, lock_win, used_iv, safe_fn, src_len_fn, srcs,
                                 avoid_ts=(), limit=10, round_idx=0, credit_check=shot_credit_card):
    """Gather clean candidate replacement timestamps for montage shots.
    Round 0 prioritizes unused footage inside the same scene (stepping backward BEFORE credits/dialogue first,
    then other unused spots in the scene window). Round 1+ widens backward further and into the source safe range."""
    d = max(0.3, float(d))
    dur_k = float(src_len_fn(srcs[k]))
    lo_s, hi_s = safe_fn(k)
    avoid = [float(x) for x in (avoid_ts or ())]

    def _ok_spot(c, gap):
        if c < 1.0 or c + d > dur_k - 1.0:
            return False
        if any(abs(c - x) < max(2.5, d) for x in avoid):
            return False
        if any(kk == k and c < b + gap and c + d > a - gap for kk, a, b in used_iv):
            return False
        return True

    raw_cands = []
    if lock_win and lock_win[0] == k:
        _, lo, hi, wlo, whi = lock_win
        if round_idx == 0:
            # Prefer earlier beats of the SAME scene (before dialogue/credits) first, then the rest of the scene window
            step_b = max(2.0, d + 0.6)
            t = max(1.0, min(lo + 30.0, dur_k - d - 1.0))
            while t >= max(1.0, wlo - 120.0):
                raw_cands.append(round(t, 2)); t -= step_b
            t = max(1.0, lo)
            while t <= min(whi - d, dur_k - d - 1.0):
                raw_cands.append(round(t, 2)); t += max(2.5, d + 0.8)
        else:
            # Wider backward search into the preceding scene before falling back to safe range
            t = max(1.0, wlo - 10.0)
            while t >= max(1.0, wlo - 420.0):
                raw_cands.append(round(t, 2)); t -= max(4.0, d + 1.5)
    # Also include safe-range spread candidates (either as round 1+ primary or when no lock_win)
    if (not lock_win) or round_idx >= 1 or len(raw_cands) < limit * 2:
        span = max(1.0, hi_s - lo_s - d)
        for q in range(1, 36):
            c = round(lo_s + (((q + round_idx * 17) * 0.6180339887) % 1.0) * span, 2)
            raw_cands.append(c)

    picked = []
    min_sep = max(2.0, d + 0.5)
    gap = LOCK_GAP if (lock_win and lock_win[0] == k and round_idx == 0) else 2.0
    for c in raw_cands:
        if len(picked) >= limit:
            break
        if not _ok_spot(c, gap):
            continue
        if any(abs(c - p) < min_sep for p in picked):
            continue
        if credit_check is not None:
            try:
                if credit_check(srcs[k], c, d):
                    continue
            except Exception:
                pass
        picked.append(c)
    return [(k, c) for c in picked]


def gemini_review_and_repair_montage(plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                                     safe_fn, src_len_fn, recut_fn, target_indices=None, avoid_ts=None,
                                     review=None, extract_strip=None, credit_check=shot_credit_card,
                                     max_rounds=2, force_replace=False):
    """Pre-join Gemini whole-edit review & montage replacement.
    Inspects cut dialogue clips + every cut montage clip (start/mid/end strip) + clean replacement candidates.
    Any montage clip flagged as credits (including colourful credits or credits over live footage) or bad is
    replaced in place with a Gemini-approved clean shot from the same scene. Never skips a beat or cancels the edit."""
    import ai_scene_finder as AISF
    if not montage_beats or (plan or {}).get("exact_cuts"):
        return {"checked": False, "replaced": 0, "bad": 0}
    if review is None and (not AISF.keys()["gemini"] or os.environ.get("VISION_VET", "1") == "0"):
        return {"checked": False, "replaced": 0, "bad": 0}
    review = review or AISF.review_edit_with_vision
    extract_strip = extract_strip or extract_shot_strip
    avoid = set(float(x) for x in (avoid_ts or ()))
    summary = plan_summary_for_vision(plan)
    total_replaced = 0
    last_bad = 0
    last_follows = True
    last_model = None
    tmp_files = []

    def _mk_tmp(name):
        p = os.path.join(WORK, name)
        tmp_files.append(p)
        return p

    try:
        d_frames = []
        for idx, db in enumerate((dialogue_beats or [])[:4]):
            p = _mk_tmp(f"er_d{idx}.jpg")
            r = extract_strip(db["path"], 0.0, max(0.3, float(db.get("dur") or 2.0)), p)
            if r: d_frames.append((idx, r))

        active_targets = list(target_indices) if target_indices is not None else list(range(len(montage_beats)))
        for rnd in range(max_rounds):
            if not active_targets:
                break
            m_frames = []
            for idx in active_targets:
                mb = montage_beats[idx]
                p = _mk_tmp(f"er_r{rnd}_m{idx}.jpg")
                r = extract_strip(mb["path"], 0.0, max(0.3, float(mb["d"])), p)
                if r: m_frames.append((idx, r))
            if not m_frames:
                break
            ref_mb = montage_beats[active_targets[0]]
            d_ref = max(float(montage_beats[i]["d"]) for i in active_targets)
            rep_cands = collect_montage_replacements(
                ref_mb["k"], d_ref, lock_win, used_iv, safe_fn, src_len_fn, srcs,
                avoid_ts=avoid, limit=min(10, max(6, len(active_targets) + 2)),
                round_idx=rnd, credit_check=credit_check
            )
            r_frames = []
            for r_idx, (rk, rt) in enumerate(rep_cands):
                p = _mk_tmp(f"er_r{rnd}_c{r_idx}.jpg")
                r = extract_strip(srcs[rk], rt, d_ref, p)
                if r: r_frames.append((r_idx, r))

            res = review(d_frames, m_frames, r_frames, summary,
                         sheet_path=_mk_tmp(f"er_sheet_{rnd}.jpg"))
            if not res:
                break
            last_follows = bool(res.get("follows_plan", True))
            last_model = res.get("model")
            bad = [i for i in (res.get("bad_montage") or []) if i in active_targets]
            if force_replace:
                for i in active_targets:
                    if i not in bad:
                        bad.append(i)
            last_bad = len(bad)
            if not bad:
                break

            clean_r = list(res.get("clean_replacements") or [])
            reps_map = dict(res.get("replacements") or {})
            used_r = set()
            unresolved = []
            replaced_now = []
            for mi in bad:
                mb = montage_beats[mi]
                avoid.add(round(float(mb["t"]), 2))
                chosen_r = reps_map.get(mi)
                if chosen_r is None or chosen_r in used_r or chosen_r >= len(rep_cands):
                    chosen_r = next((ri for ri in clean_r if ri not in used_r and ri < len(rep_cands)), None)
                if chosen_r is None:
                    unresolved.append(mi)
                    continue
                used_r.add(chosen_r)
                nk, nt = rep_cands[chosen_r]
                recut_fn(mb, nk, nt)
                total_replaced += 1
                replaced_now.append(mi)
            log(f"ER:fix:{total_replaced}")
            if not unresolved:
                if replaced_now and rnd + 1 < max_rounds:
                    active_targets = replaced_now
                    continue
                break
            # Ban rejected candidate timestamps so next round fetches fresh ones
            for r_idx, (_, rt) in enumerate(rep_cands):
                if r_idx not in clean_r:
                    avoid.add(round(float(rt), 2))
            active_targets = unresolved
    finally:
        for p in tmp_files:
            try:
                if os.path.exists(p): os.remove(p)
            except Exception:
                pass
    out = {"checked": True, "replaced": total_replaced, "bad": last_bad,
           "follows_plan": last_follows, "model": last_model}
    QA["prejoin_vision"] = out
    return out


def verify_and_repair_final_video(out_path, plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                                  safe_fn, src_len_fn, box, recut_fn, rerender_fn,
                                  verify_final=None, review=None, extract_strip=None,
                                  credit_check=shot_credit_card, render_credit_check=montage_credits_in_render,
                                  max_repairs=2):
    """Post-render full-video Gemini vision verification (plus local credit-card safety net).
    If ANY rendered montage beat shows credits (plain, colourful/stylized, or overlaid on live footage) or other mess,
    replaces ONLY those beat(s) with Gemini-approved clean shots from the same scene and re-renders. Never cancels."""
    import ai_scene_finder as AISF
    if not montage_beats or (plan or {}).get("exact_cuts"):
        return {"checked": False, "ok": True, "repairs": 0}
    use_gemini = (verify_final is not None) or (bool(AISF.keys()["gemini"]) and os.environ.get("VISION_VET", "1") != "0")
    verify_final = verify_final or AISF.verify_final_video_with_vision
    extract_strip = extract_strip or extract_shot_strip
    summary = plan_summary_for_vision(plan)
    avoid = set()
    repairs = 0
    last_ok = True
    last_follows = True
    last_bad = []
    last_model = None

    for attempt in range(max_repairs + 1):
        tmp_files = []
        try:
            bad_set = set()
            # 1. Gemini vision check on the actual rendered MP4 (dialogue + every montage beat)
            if use_gemini:
                d_frames = []
                for idx, db in enumerate((dialogue_beats or [])[:4]):
                    p = os.path.join(WORK, f"fv_a{attempt}_d{idx}.jpg"); tmp_files.append(p)
                    r = extract_strip(out_path, float(db["t0"]), max(0.3, float(db["t1"]) - float(db["t0"])), p, crop_box=box)
                    if r: d_frames.append((idx, r))
                m_frames = []
                for idx, mb in enumerate(montage_beats):
                    p = os.path.join(WORK, f"fv_a{attempt}_m{idx}.jpg"); tmp_files.append(p)
                    r = extract_strip(out_path, float(mb["t0"]), max(0.3, float(mb["t1"]) - float(mb["t0"])), p, crop_box=box)
                    if r: m_frames.append((idx, r))
                if m_frames:
                    res = verify_final(d_frames, m_frames, summary,
                                       sheet_path=os.path.join(WORK, f"fv_sheet_{attempt}.jpg"))
                    if res is not None:
                        last_follows = bool(res.get("follows_plan", True))
                        last_model = res.get("model")
                        for bi in (res.get("bad_montage") or []):
                            if 0 <= bi < len(montage_beats):
                                bad_set.add(bi)

            # 2. Local pixel safety net per beat (zero-cost backup if Gemini was unavailable)
            if render_credit_check is not None:
                for idx, mb in enumerate(montage_beats):
                    try:
                        n_cr = render_credit_check(out_path, float(mb["t0"]), float(mb["t1"]), box)
                        if n_cr:
                            bad_set.add(idx)
                    except Exception:
                        pass

            last_bad = sorted(bad_set)
            last_ok = len(last_bad) == 0
            if last_ok or attempt >= max_repairs:
                break

            # Repair ONLY the flagged montage beats and re-render
            for bi in last_bad:
                avoid.add(round(float(montage_beats[bi]["t"]), 2))
            rep_info = gemini_review_and_repair_montage(
                plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                safe_fn, src_len_fn, recut_fn, target_indices=last_bad, avoid_ts=avoid,
                review=review, extract_strip=extract_strip, credit_check=credit_check, max_rounds=2,
                force_replace=True
            )
            # If Gemini was unavailable or left any beat still unreplaced, fall back to clean local replacement
            replaced_any = int(rep_info.get("replaced") or 0) > 0
            for bi in last_bad:
                mb = montage_beats[bi]
                if round(float(mb["t"]), 2) in avoid:
                    cands = collect_montage_replacements(
                        mb["k"], mb["d"], lock_win, used_iv, safe_fn, src_len_fn, srcs,
                        avoid_ts=avoid, limit=6, round_idx=attempt + 1, credit_check=credit_check
                    )
                    if cands:
                        nk, nt = cands[0]
                        recut_fn(mb, nk, nt)
                        replaced_any = True
            if not replaced_any:
                break
            rerender_fn()
            repairs += 1
            log(f"FV:repair:{repairs}")
        finally:
            for p in tmp_files:
                try:
                    if os.path.exists(p): os.remove(p)
                except Exception:
                    pass

    out = {"checked": True, "ok": last_ok, "follows_plan": last_follows,
           "bad_beats": last_bad, "repairs": repairs, "model": last_model}
    QA["final_vision_qa"] = out
    return out


# ---------------- final credits / intro / title-card / trailer guard (BiBi Dec 24) ----------------
# Credits scenes, trailers and the film/episode's own intro-type footage (studio logos, opening titles, title cards)
# must not appear anywhere in the edit. The final render is checked beat by beat (dialogue part + montage). A bad beat
# is replaced with clean footage and the edit is rendered and checked again; only when no clean replacement exists
# does the edit fail, with the clear code "credits".
LOGO_MAX_SEC = 15.0          # studio logos sit at the very start of a file
CARD_MIN_FRAMES = 2          # >= 2 sampled frames (3 per second) must look like a card: one odd frame is not enough


def _beat_frames(path, t0, t1, box=None, canvas=(2160, 3840), sps=3.0):
    """Sampled RGB frames of the rendered picture area of [t0, t1] in the output. -> array or None."""
    try:
        if t0 is None or t1 is None or float(t1) - float(t0) < 0.25:
            return None
        pr = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                                 "stream=width,height", "-of", "json", path], text=True, timeout=30))
        W, H = int(pr["streams"][0]["width"]), int(pr["streams"][0]["height"])
        vf = ""
        if box:
            sx, sy = W / float(canvas[0]), H / float(canvas[1])
            bx, by, bw, bh = [int(round(v * s)) for v, s in zip(box, (sx, sy, sx, sy))]
            bx, by = max(0, bx), max(0, by); bw, bh = min(bw, W - bx), min(bh, H - by)
            if bw >= 16 and bh >= 16:
                iw, ih = int(bw * 0.9) // 2 * 2, int(bh * 0.9) // 2 * 2
                vf = f"crop={iw}:{ih}:{bx + (bw - iw) // 2}:{by + (bh - ih) // 2},"
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{float(t0) + 0.05:.2f}", "-i", path, "-t", f"{float(t1) - float(t0) - 0.1:.2f}",
                              "-vf", vf + f"fps={sps},scale=160:90", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True, timeout=120).stdout
        nf = len(raw) // (160 * 90 * 3)
        if nf < 1:
            return None
        return np.frombuffer(raw[:nf * 160 * 90 * 3], np.uint8).reshape(nf, 90, 160, 3)
    except Exception:
        return None


def _title_card_frame(rgb):
    """Flat title card / plain studio-logo card: one flat background colour fills almost the whole picture and the
    picture has almost no texture. Normal dark scenes keep texture (noise, shapes, faces), so they are not cards."""
    try:
        a = np.asarray(rgb, dtype=np.float32)
        if a.ndim != 3 or a.size == 0:
            return False
        g = a[..., :3].mean(axis=2)
        gx = np.abs(np.diff(g, axis=1)); gy = np.abs(np.diff(g, axis=0))
        edges = float((gx > 40).mean() + (gy > 40).mean()) / 2.0
        med = np.median(a[..., :3].reshape(-1, 3), axis=0)
        near = float((np.abs(a[..., :3] - med).max(axis=2) < 24.0).mean())
        return bool(near >= 0.82 and edges < 0.035)
    except Exception:
        return False


def beat_bad_frames(path, t0, t1, box=None):
    """-> (credit/title-card frames, flat-card frames, sampled frames) for one beat of the final render."""
    arr = _beat_frames(path, t0, t1, box)
    if arr is None:
        return 0, 0, 0
    cards = sum(1 for i in range(len(arr)) if credit_card_frame(arr[i]))
    flat = sum(1 for i in range(len(arr)) if _title_card_frame(arr[i]))
    return cards, flat, len(arr)


def beat_is_bad(path, t0, t1, box, src_t=None, safe=None):
    """True when a beat of the final render shows credits / a title card / a studio logo / intro-type footage.
    safe = (lo, hi) allowed source range (intro/OP head and credits/ED tail excluded)."""
    cards, flat, nf = beat_bad_frames(path, t0, t1, box)
    if nf <= 0:
        return False
    if cards >= min(CARD_MIN_FRAMES, nf) and cards >= 0.34 * nf:
        return True
    if flat >= min(CARD_MIN_FRAMES, nf) and flat >= 0.5 * nf:
        return True
    if src_t is not None:
        st = float(src_t)
        if st < LOGO_MAX_SEC and (cards >= 1 or flat >= 1):   # very start of the file: studio logos / distributor cards
            return True
        if safe is not None and (st < float(safe[0]) or st >= float(safe[1])):
            # inside the opening / ending zone the same share thresholds as the normal rule apply: a few dark
            # story frames are not credits, a beat that is mostly card / flat frames still is
            if cards >= min(CARD_MIN_FRAMES, nf) and cards >= 0.34 * nf:
                return True
            if flat >= min(CARD_MIN_FRAMES, nf) and flat >= 0.5 * nf:
                return True
    return False


def guard_vision_labels(out_path, dialogue_beats, montage_beats, box, classify=None, extract_strip=None):
    """Gemini vision label for every beat of the final render (dialogue part + montage), from strips of sampled frames
    of the picture area. -> {"D<i>": {...}, "M<i>": {...}} or None when Gemini gave no answer."""
    import ai_scene_finder as AISF
    if classify is None and (not AISF.keys()["gemini"] or os.environ.get("VISION_VET", "1") == "0"):
        return None
    classify = classify or AISF.classify_footage_with_vision
    extract_strip = extract_strip or extract_shot_strip
    items, tmp = [], []
    try:
        for pre, beats, tk in (("D", dialogue_beats or [], "src_t"), ("M", montage_beats or [], "t")):
            for i, b in enumerate(beats):
                try:
                    t0, t1 = float(b["t0"]), float(b["t1"])
                except Exception:
                    continue
                p = os.path.join(WORK, f"cg_{pre}{i}_{len(tmp)}.jpg"); tmp.append(p)
                r = extract_strip(out_path, t0, max(0.3, t1 - t0), p, crop_box=box)
                if r:
                    items.append((f"{pre}{i}", r))
        if not items:
            return None
        res = classify(items)
        if isinstance(res, dict):
            res = {k: v for k, v in res.items() if k != "_model"}
        return res or None
    except Exception as e:
        log(f"CG:vx:{type(e).__name__}")
        return None
    finally:
        for p in tmp:
            try:
                if os.path.exists(p): os.remove(p)
            except Exception:
                pass


def _src_spot_bad(src, t, d):
    """Local backup check of a source spot: credit / title card or black."""
    try:
        return bool(shot_credit_card(src, t, d) or spot_is_black(src, t, d))
    except Exception:
        return False


def _scene_line_groups(db, srcs, subs_fn):
    """Occurrences of the planned scene of a dialogue beat in the sources' subtitles.
    -> (tracks, [(k, a, e)]) with cue index ranges from the opening line to the planned end line."""
    text = str(db.get("text") or "").strip()
    end_t = str(db.get("end_text") or "").strip()
    tracks, occ = {}, []
    if not text:
        return tracks, occ
    for k in srcs:
        try:
            tracks[k] = subs_fn(k) or []
        except Exception:
            tracks[k] = []
    for k, L in tracks.items():
        try:
            hits = [a_ for sc_, a_, _b in sub_cands(L, text, None) if sc_ >= 85]
        except Exception:
            hits = []
        for a_ in hits:
            e_ = None
            if end_t and norm(end_t) != norm(text):
                try:
                    eh = sorted(b_ for sc_, _a2, b_ in sub_cands(L, end_t, None) if sc_ >= 80 and b_ >= a_
                                and 0 <= float(L[b_][0]) - float(L[a_][0]) < 240.0)
                except Exception:
                    eh = []
                if eh:
                    e_ = eh[0]
            if e_ is None:
                e_ = a_
                while e_ + 1 < len(L) and float(L[e_ + 1][0]) - float(L[e_][1]) <= 8.0 and float(L[e_ + 1][0]) - float(L[a_][0]) < 240.0:
                    e_ += 1
            occ.append((k, a_, e_))
    return tracks, occ


def _distinct_lines(items):
    uniq = []
    for h in items:
        h = re.sub(r"\s+", " ", str(h or "")).strip()
        if h and not any(_line_sim(h, u) >= 85 for u in uniq):
            uniq.append(h)
    return uniq


def _scene_line_of_words(words, tracks, occ):
    """The planned-scene subtitle line these caption words are, only when exactly one distinct line fits."""
    txt = " ".join(str(w) for w in words).strip()
    if len(txt.split()) < 2 or _CREDITISH.search(txt):
        return ""
    hits = []
    for k, a_, e_ in occ:
        L = tracks[k]
        for x in range(a_, e_ + 1):
            lt = str(L[x][2])
            if _CREDITISH.search(lt) or len(toks(lt)) < 2:
                continue
            if _line_sim(txt, lt) >= 85:
                hits.append(lt)
    uniq = _distinct_lines(hits)
    return uniq[0] if len(uniq) == 1 else ""


def _line_at_rows(L, rows, t):
    """Line spoken at source time t among cue indexes rows (covering cue, or the next cue within a 1 s lead)."""
    cov = [x for x in rows if float(L[x][0]) - 0.15 <= t <= float(L[x][1])]
    if len(cov) == 1:
        return str(L[cov[0]][2])
    if len(cov) > 1:
        return ""
    nxt = [x for x in rows if float(L[x][0]) > t]
    if nxt:
        x = min(nxt, key=lambda y: float(L[y][0]))
        if float(L[x][0]) - t <= 1.0:
            return str(L[x][2])
    return ""


def _piece_caps_are_dialogue(b_, tracks, occ):
    t = str(b_.get("beat_caps") or "").strip()
    if not t or _CREDITISH.search(t):
        return False
    for k, a_, e_ in occ:
        for x in range(a_, e_ + 1):
            if _line_sim(t, str(tracks[k][x][2])) >= 75:
                return True
    return False


def piece_line_from_clip_caps(db, srcs, subs_fn, beats=None):
    """Later piece of a tightened dialogue clip whose own captions and audio are unusable (credits / intro).
    The clip is one continuous stretch of the source and its caption words carry clip times, so:
    - caption words inside this piece that are a planned-scene line name the line;
    - else earlier or later caption words of the same clip that are a planned-scene line anchor the clip: the
      piece starts (piece_off + LEAD_PAD - anchor word clip time) from that line's start, read on every
      occurrence of that line; used only when all occurrences give the same line;
    - else a clean sibling piece of the same clip in beats (via its captions or Whisper on its own audio)
      anchors the clip, used only when all occurrences give the same line.
    -> line text or ""."""
    off = max(0.0, float(db.get("piece_off") or 0.0))
    if off <= 0.2 or subs_fn is None:
        return ""
    caps = sorted((float(a), float(b), str(w)) for a, b, w in (db.get("clip_caps") or []))
    tracks, occ = _scene_line_groups(db, srcs, subs_fn)
    if not occ:
        return ""
    dur = float(db.get("dur") or 0.0) or 4.0

    def clean(ln):
        return ln if ln and not _CREDITISH.search(ln) else ""

    def anchor_from_line(ln_anc, delta, direction="both"):
        found = []
        for k, a_, e_ in occ:
            L = tracks[k]
            for x in range(a_, e_ + 1):
                if _line_sim(str(L[x][2]), ln_anc) >= 85:
                    if direction == "after":
                        rows = list(range(x, e_ + 1)) + [y for y in range(e_ + 1, min(len(L), e_ + 4))]
                    elif direction == "before":
                        rows = list(range(a_, x + 1))
                    else:
                        rows = list(range(a_, min(len(L), e_ + 4)))
                    ln = _line_at_rows(L, rows, float(L[x][0]) + delta)
                    if ln:
                        found.append(ln)
        uniq = _distinct_lines(found)
        return clean(uniq[0]) if len(uniq) == 1 else ""

    def best_phrase_anchor(word_list, pick_latest=True):
        best = None
        for s_ in range(len(word_list)):
            for e_ in range(s_ + 1, min(len(word_list), s_ + 18)):   # exclusive end
                phrase = [w for _t, w in word_list[s_:e_ + 1]]
                ln = _scene_line_of_words(phrase, tracks, occ)
                if not ln:
                    continue
                lw, pw = toks(ln), toks(" ".join(phrase))
                if len(pw) < len(lw) - 1 or len(pw) > len(lw) + 1:
                    continue                         # only the whole line anchors its start
                first_t = word_list[s_][0]
                if best is None or (first_t >= best[0] if pick_latest else first_t < best[0]):
                    best = (first_t, ln)
        return best

    # 1. words inside the piece
    inside = [w for a, b, w in caps if off - 0.3 <= a < off + dur]
    if inside:
        ln = clean(_scene_line_of_words(inside[:16], tracks, occ))
        if ln:
            return ln

    # 2. earlier caption words of the same clip that are a scene line
    earlier = [(a, w) for a, b, w in caps if a < off - 0.3]
    best = best_phrase_anchor(earlier, pick_latest=True)
    if best is not None:
        t_anc, ln_anc = best
        ln = anchor_from_line(ln_anc, off + LEAD_PAD - t_anc, "after")
        if ln:
            return ln

    # 3. later caption words of the same clip that are a scene line
    later = [(a, w) for a, b, w in caps if a >= off + dur - 0.3]
    best_later = best_phrase_anchor(later, pick_latest=False)
    if best_later is not None:
        t_anc, ln_anc = best_later
        ln = anchor_from_line(ln_anc, off + LEAD_PAD - t_anc, "before")
        if ln:
            return ln

    # 4. sibling pieces of the same clip in beats (clean captions first, then Whisper on sibling audio)
    if beats and db.get("src_t") is not None:
        sibs = []
        for b_ in beats:
            if b_ is db or b_.get("k") != db.get("k") or str(b_.get("text") or "") != str(db.get("text") or ""):
                continue
            if b_.get("src_t") is None:
                continue
            b_off = max(0.0, float(b_.get("piece_off") or 0.0))
            if abs(off - b_off) <= 0.2:
                continue
            if abs((float(db["src_t"]) - float(b_["src_t"])) - (off - b_off)) <= 0.3:
                sibs.append((abs(off - b_off), b_off, b_))
        sibs.sort(key=lambda x: x[0])
        for _d, b_off, b_ in sibs:
            if not _piece_caps_are_dialogue(b_, tracks, occ):
                continue
            if b_off <= 0.2:
                found = []
                for k, a_, e_ in occ:
                    L = tracks[k]
                    ln = _line_at_rows(L, list(range(a_, min(len(L), e_ + 4))), float(L[a_][0]) - LEAD_PAD + off)
                    if ln:
                        found.append(ln)
                uniq = _distinct_lines(found)
                ln = clean(uniq[0]) if len(uniq) == 1 else ""
                if ln:
                    return ln
            else:
                ln_b = _scene_line_of_words(str(b_.get("beat_caps") or "").split()[:16], tracks, occ)
                if ln_b:
                    ln = anchor_from_line(ln_b, off - b_off, "after" if b_off < off else "before")
                    if ln:
                        return ln
        for _d, b_off, b_ in sibs:
            bk = b_.get("k")
            if bk not in srcs:
                continue
            try:
                if _esub_src(srcs[bk]):
                    continue
                b_dur = float(b_.get("dur") or 0.0) or 3.0
                ws = src_words(srcs[bk], float(b_["src_t"]), b_dur)
            except Exception:
                ws = []
            heard_clip = [(b_off + float(a_), str(getattr(w_, "raw", "") or w_))
                          for a_, _b, w_ in (ws or []) if -0.05 <= float(a_) < b_dur]
            if not heard_clip:
                continue
            anc = best_phrase_anchor(heard_clip, pick_latest=(b_off < off))
            if anc is not None:
                t_anc, ln_anc = anc
                ln = anchor_from_line(ln_anc, off + LEAD_PAD - t_anc, "after" if b_off < off else "before")
                if ln:
                    return ln
    return ""


def piece_line_from_offset(db, srcs, subs_fn):
    """Later piece of a tightened clip whose own captions are unusable (credits / intro text): the planned line
    spoken at that piece's start is the source subtitle line that sits `piece_off` seconds after the scene's
    opening line, read at another (clean) occurrence of the opening line in the file's subtitles."""
    off = max(0.0, float(db.get("piece_off") or 0.0))
    text = str(db.get("text") or "").strip()
    if off <= 0.2 or not text or subs_fn is None:
        return ""
    votes = {}
    for k in srcs:
        try:
            L = subs_fn(k) or []
        except Exception:
            L = []
        try:
            occ = [c_ for c_ in sub_cands(L, text, None) if c_[0] >= 85]
        except Exception:
            occ = []
        for _sc, a, _b in occ:
            t_open = float(L[a][0])
            if k == db.get("k") and db.get("src_t") is not None and abs(t_open + off - float(db["src_t"])) < 3.0:
                continue                                   # the bad spot itself
            want = t_open + off
            row = next((r_ for r_ in L[a:] if float(r_[0]) - 0.3 <= want <= float(r_[1]) + 0.3), None)
            if row is None:
                nxt = [r_ for r_ in L[a:] if float(r_[0]) >= want - 0.3]
                row = nxt[0] if nxt and float(nxt[0][0]) - want <= 2.0 else None
            if row is None:
                continue
            ln = re.sub(r"\s+", " ", str(row[2])).strip()
            if ln and not _CREDITISH.search(ln):
                votes[ln] = votes.get(ln, 0) + 1
    if not votes:
        return ""
    ln = max(votes.items(), key=lambda kv: kv[1])[0]
    # BiBi Dec 24: an offset is only an estimate (edit seconds, skipped gaps): use it only when the piece's own
    # audio / subtitles, or the clip's captions of that piece, show this same line.
    return ln if _piece_line_confirmed(db, srcs, subs_fn, ln) else ""


def _piece_line_confirmed(db, srcs, subs_fn, line):
    if not line:
        return False
    x0 = max(0.0, float(db.get("piece_off") or 0.0))
    caps = [(float(a), float(b), str(w)) for a, b, w in (db.get("clip_caps") or [])]
    if caps:
        d_ = float(db.get("dur") or 0.0) or 6.0
        seg = " ".join(w for a, _b, w in caps if x0 - 0.3 <= a < x0 + d_)
        if seg and not _CREDITISH.search(seg) and _line_sim(seg, line) >= 80:
            return True
    k = db.get("k")
    if k is None or db.get("src_t") is None:
        return False
    t = float(db["src_t"]); d_ = float(db.get("dur") or 0.0) or 4.0
    try:
        L = subs_fn(k) or []
    except Exception:
        L = []
    near = " ".join(str(r_[2]) for r_ in L if float(r_[1]) >= t - 0.3 and float(r_[0]) <= t + d_ + 0.3)
    if near and not _CREDITISH.search(near) and _line_sim(near, line) >= 80:
        return True
    try:
        src = srcs[k]
        if _esub_src(src):
            return False
        heard = " ".join(str(getattr(w_, "raw", "") or w_) for a_, _b, w_ in src_words(src, t, d_) if -0.05 <= a_ < d_)
    except Exception:
        heard = ""
    return bool(heard and not _CREDITISH.search(heard) and _line_sim(heard, line) >= 80)


def find_clean_dialogue_footage(db, srcs, subs_fn, used_iv, dur, audio_check=None, vision_ok=None, piece_line_fn=None,
                               many=False, beats=None):
    """The SAME planned dialogue somewhere else with clean footage: every subtitle occurrence of the planned
    start line (whole track, every source), best text match first; each must pass the local card/black check,
    the audio check (the file's own audio / subtitles confirm the planned line there) and, when Gemini answers,
    Gemini's look at that spot. Never a random nearby scene: without the planned line text nothing is picked.
    -> (k, t) or None."""
    text = str(db.get("text") or "").strip()
    if not text or subs_fn is None:
        return None
    db = dict(db, _probe_text=text)
    off = max(0.0, float(db.get("piece_off") or 0.0))
    back = 0.3
    if off > 0.2 and piece_line_fn is not None:
        # a later piece of a tightened clip: look for the line spoken at THIS piece's start, not the scene opening
        try:
            pl_ = str(piece_line_fn(db) or "").strip()
        except Exception:
            pl_ = ""
        if not pl_:
            # piece captions unusable: read the piece's planned line from the source subtitles at opening + offset
            pl_ = piece_line_from_offset(db, srcs, subs_fn)
        if not pl_:
            # still unknown: the clip's own caption timeline (earlier dialogue words of the same clip, or the
            # opening when the clip's first piece is clean dialogue) names the line when it is unique
            try:
                pl_ = piece_line_from_clip_caps(db, srcs, subs_fn, beats)
            except Exception:
                pl_ = ""
        if pl_:
            text, off, back = pl_, 0.0, 0.15
        else:
            return [] if many else None      # planned line of this piece unknown: never place it unchecked
    db["_probe_text"] = text
    tw = text.split()
    probes = [text] if len(tw) <= 12 else [text, " ".join(tw[:10])]   # a long cut: its opening line finds the same dialogue
    cands = []
    for k in srcs:
        try:
            L = subs_fn(k) or []
        except Exception:
            L = []
        if not L:
            continue
        try:
            found = [c_ for pr_ in probes for c_ in sub_cands(L, pr_, None)]
        except Exception:
            found = []
        for sc, a, _b in found:
            if sc < 85:
                continue
            t = max(0.0, float(L[a][0]) - back + off)
            if k == db.get("k") and db.get("src_t") is not None and abs(t - float(db["src_t"])) < max(3.0, dur):
                continue                                   # the bad spot itself
            if any(kk == k and t < b_ + 0.2 and t + dur > a_ - 0.2 for kk, a_, b_ in used_iv or []):
                continue                                   # footage already used in the edit (no repeats)
            cands.append((-int(sc), abs(t - float(db.get("src_t") or t)), k, t))
    cands.sort()
    good_ = []
    for _sc, _dist, k, t in cands[:8]:
        if _src_spot_bad(srcs[k], t, dur):
            continue
        if audio_check is not None:
            try:
                if not audio_check(k, t, db):
                    continue
            except Exception:
                continue
        if vision_ok is not None:
            try:
                if vision_ok(k, t, dur) is False:
                    continue
            except Exception:
                pass
        good_.append((k, t))
        if not many:
            return k, t
    if many:
        return good_
    return None


class _RepairCapsFailed(Exception):
    """A repaired dialogue beat could not get captions timed to its new speech."""


def guard_final_footage(out_path, plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv, safe_fn, src_len_fn,
                        box, recut_fn, rerender_fn, max_rounds=3, classify=None, extract_strip=None,
                        dlg_recut_fn=None, dlg_find_fn=None, spot_vision_ok=None, dlg_caps_fn=None):
    """Check the final render for credits / trailer / intro / logo / title-card footage in the dialogue part and the
    montage, for normal plans AND exact reference-copy plans. Gemini vision labels sampled frames of every beat
    (colourful logos, opening / OP sequences, trailers, colourful credits); the pixel heuristics are the backup when
    Gemini gives no answer. Bad montage beats are replaced with clean footage from the same scene (same beat length,
    so the song and the timeline never move). A bad dialogue beat is replaced by the SAME planned dialogue's clean
    footage found again on the file's subtitles/audio (picture + voice together, so lips stay in sync), same length.
    Only when that cannot be found does the edit fail with 'credits', so the queue tries another source file."""
    rounds = 0
    replaced = 0
    vision_used = False
    bad_d, bad_m = [], []

    def _safe_of(b, key):
        try:
            return safe_fn(b[key]) if b.get(key) is not None else None
        except Exception:
            return None

    for rnd in range(max_rounds + 1):
        labels = guard_vision_labels(out_path, dialogue_beats, montage_beats, box, classify, extract_strip)
        if labels:
            vision_used = True
        bad_d, bad_m = [], []
        for i, db in enumerate(dialogue_beats or []):
            h = beat_is_bad(out_path, db.get("t0"), db.get("t1"), box, db.get("src_t"), _safe_of(db, "k"))
            v = (labels or {}).get(f"D{i}")
            if (v["bad"] if v is not None else False) or (h and not (v is not None and v.get("label") == "scene" and v.get("confidence", 0) >= 0.8)):
                bad_d.append(i)
        for i, mb in enumerate(montage_beats or []):
            h = beat_is_bad(out_path, mb.get("t0"), mb.get("t1"), box, mb.get("t"), _safe_of(mb, "k"))
            v = (labels or {}).get(f"M{i}")
            if (v["bad"] if v is not None else False) or (h and not (v is not None and v.get("label") == "scene" and v.get("confidence", 0) >= 0.8)):
                bad_m.append(i)
        if not bad_d and not bad_m:
            break
        if rnd >= max_rounds:
            break
        rounds += 1
        changed = False
        still_d = []
        for i in bad_d:
            db = dialogue_beats[i]
            dur = max(0.3, float(db.get("t1") or 0) - float(db.get("t0") or 0))
            picks = None
            if dlg_recut_fn is not None and dlg_find_fn is not None:
                try:
                    picks = dlg_find_fn(db, dur)
                except Exception as e:
                    log(f"CG:dx:{type(e).__name__}"); picks = None
            if picks is None:
                picks = []
            elif isinstance(picks, tuple):
                picks = [picks]
            done_ = False
            for pick in picks:
                if dlg_caps_fn is not None:
                    try:
                        ok_c, caps_c = dlg_caps_fn(db, pick[0], pick[1], dur)
                    except Exception as e:
                        note(stage="guard_caption_retime", err=type(e).__name__); ok_c, caps_c = False, None
                    if not ok_c:
                        # captions cannot be timed to this candidate's speech: never keep out-of-sync captions
                        log("CG:dcapx"); continue
                    db["_repair_caps"] = caps_c
                try:
                    dlg_recut_fn(db, pick[0], pick[1])
                except _RepairCapsFailed:
                    db.pop("_repair_caps", None)
                    log("CG:dcapx"); continue
                used_iv.append((pick[0], float(pick[1]), float(pick[1]) + dur))
                changed = True; replaced += 1; done_ = True
                log("CG:dfix")
                break
            if not done_:
                still_d.append(i); continue
        bad_d = still_d
        for i in bad_m:
            mb = montage_beats[i]
            avoid = [float(mb["t"])]
            cands = collect_montage_replacements(mb["k"], mb["d"], lock_win, used_iv, safe_fn, src_len_fn, srcs,
                                                 avoid_ts=avoid, limit=8, round_idx=rnd, credit_check=shot_credit_card)
            pick = None
            for nk, nt in cands or []:
                if _src_spot_bad(srcs[nk], nt, mb["d"]):
                    continue
                if float(nt) < LOGO_MAX_SEC:
                    continue
                try:
                    s_lo, s_hi = safe_fn(nk)
                    if float(nt) < float(s_lo) or float(nt) + float(mb["d"]) > float(s_hi):
                        continue
                except Exception:
                    pass
                if spot_vision_ok is not None:
                    try:
                        if spot_vision_ok(nk, nt, mb["d"]) is False:
                            continue
                    except Exception:
                        pass
                pick = (nk, nt); break
            if pick is None:
                continue
            recut_fn(mb, pick[0], pick[1])
            changed = True; replaced += 1
        if bad_d:
            if changed:
                rerender_fn()
            break
        if not changed:
            break
        rerender_fn()
        log(f"CG:repair:{rounds}")
    out = {"checked": True, "bad_dialogue": bad_d, "bad_montage": bad_m, "replaced": replaced, "rounds": rounds,
           "vision": vision_used, "exact": bool((plan or {}).get("exact_cuts"))}
    QA["credits_guard"] = out
    if bad_d or bad_m:
        log("CG:fail")
        raise RuntimeError("credits/intro/trailer footage remains: no clean replacement found")
    if replaced:
        log(f"CG:fixed:{replaced}")
    else:
        log("CG:ok")
    return out


ESUB_MIN = 80     # planned line vs the file's own English subtitle cue (fuzzy score) for Japanese-audio anime

def esub_match_block(L, start_txt, end_txt, ap, pad, cap):
    """BiBi Dec 21 (anime, Japanese audio + English soft subtitles): the planned English lines are matched against the
    file's OWN embedded English subtitle cues (same file, so no release offset). No English speech recognition here:
    the audio is Japanese, so English whisper would reject every correct match. -> match dict like match_block."""
    S = [c for c in sub_cands(L, start_txt, ap) if c[0] >= ESUB_MIN] if L else []
    E = ([c for c in sub_cands(L, end_txt, ap) if c[0] >= ESUB_MIN] if end_txt else S) if L else []
    pairs = []
    for s1, a1, _b1 in S:
        for s2, _a2, b2 in E:
            if b2 < a1: continue
            span_lim = max(cap + 4, 48.0) if (s1 >= 90 and s2 >= 90) else cap + 4
            if L[b2][1] - L[a1][0] > span_lim: continue
            dist = abs(L[a1][0] - ap) if ap is not None else 0
            pairs.append((-(s1 + s2), dist, a1, b2, s1, s2))
    if not pairs:
        log("M:esub:x")
        return {"verified": False, "method": "esub_not_found", "closest_start": closest_lines(L, start_txt, ap) if L else [],
                "closest_end": (closest_lines(L, end_txt, ap) if (L and end_txt) else None)}
    pairs.sort()
    _, _, a1, b2, s1, s2 = pairs[0]
    st = max(0.0, L[a1][0] - float(pad[0])); en = L[b2][1] + float(pad[-1])
    if en - st > cap and not (s1 >= 90 and s2 >= 90 and en - st <= 48.0): en = st + cap
    log("M:esub")
    return {"st": st, "en": en, "ws": [], "caption": sub_caption(L, a1, b2), "cues": cue_times(L, a1, b2, st), "cue_st": st,
            "verified": True, "unverified": False, "method": "esub_subtitle", "score": [round(s1), round(s2)],
            "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": "",
            "tried": [{"s1": round(s1), "s2": round(s2), "t": round(L[a1][0], 1), "esub": True}]}

def esub_caps(L, st, d):
    """BiBi Dec 21: clip-relative caption words straight from the file's own English subtitle cues inside [st, st+d]
    (words spread inside each cue, clamped to the clip). Japanese audio: no English word timing exists, the cue
    times of the embedded track are this file's own speech times; snap_onsets later moves words onto voice onsets."""
    out, prev = [], None
    st, d = float(st), float(d)
    for a, b, t in L or []:
        if b <= st + 0.05 or a >= st + d - 0.05: continue
        if prev is not None and norm(t) == norm(prev[2]) and a < prev[1]: continue
        prev = (a, b, t)
        ww = [w for w in re.sub(r"^\s*-\s*|\s-\s", " ", t).split() if norm(w)]
        if not ww: continue
        step = max(0.05, (b - a) / len(ww))
        for q, w in enumerate(ww):
            a_, b_ = a - st + q * step, a - st + (q + 1) * step
            if a_ < -0.05 or a_ >= d - 0.05: continue
            out.append((max(0.0, a_), min(d, max(b_, a_ + 0.08)), w))
    return mono(out, d) if out else []

def relaxed_or_fallback(src, start_txt, end_txt, ap, pad, cap):
    """relaxed in-order fuzzy match of the planned line in the demucs-vocals transcript of ap+-120 s (cached chunks).
    BiBi Dec 21: no blind fallback any more. If the planned words are not heard, the block fails (empty result)
    instead of cutting whatever someone says near approx_time."""
    es = toks(start_txt); ee = toks(end_txt or "")
    ws = vwords(src, ap - 120, ap + 120) if ap is not None else []
    cands_ = []
    for rs, i0, j0 in seq_scores(es, ws, 0, len(ws)):
        need = 0.75 if len(es) <= 4 else 0.6
        if rs < need: continue
        cands_.append((rs, -abs(ws[i0][0] - ap), i0, j0))
    for best in sorted(cands_, reverse=True):
        rs, _, i0, j1 = best
        hi = [q for q in range(i0, len(ws)) if ws[q][1] <= ws[i0][0] + min(cap, 14.0)]
        if ee:
            e_ = [e for e in seq_scores(ee, ws, i0, (hi[-1] + 1) if hi else i0 + 1) if e[0] >= 0.4 and e[2] is not None]
            if not e_: continue   # the planned end line must be heard too
            j1 = max(e_, key=lambda e: (e[0], e[2]))[2]
        q = j1
        while q + 1 < len(ws) and ws[q + 1][0] - ws[q][1] < 0.7 and ws[q + 1][1] - ws[i0][0] <= min(cap, 12.0): q += 1
        j1 = max(j1, q) if not ee else j1
        st = max(0.0, ws[i0][0] - float(pad[0])); en = min(st + cap, ws[j1][1] + float(pad[-1]))
        seg = [(a - st, b - st, w) for a, b, w in ws[i0:j1 + 1]]
        log("M:rx")
        return {"st": st, "en": en, "ws": seg, "caption": [w[2].raw for w in seg], "heard": " ".join(w[2] for w in seg)[:300],
                "verified": False, "unverified": True, "method": "relaxed_transcript", "score": round(rs, 2), "matched": ""}
    log("M:nofb")
    return {"verified": False, "method": "not_found"}

def speech_spans(caps, dur, gap=0.5, pad=0.15):
    """merged spoken-word spans (for ducking music only while someone talks)"""
    out = []
    for a, b, _ in sorted(caps):
        a, b = max(0.0, a - pad), min(dur, b + pad)
        if out and a - out[-1][1] < gap: out[-1][1] = max(out[-1][1], b)
        else: out.append([a, b])
    return [(a, b) for a, b in out] or [(0.0, dur)]

def speech_only(caps, ws, tol=0.3):
    """drop caption words that fall where nobody is actually speaking (no heard word nearby)"""
    if not ws or not caps: return caps
    heard = [(a, b) for a, b, _ in ws]
    ok = [any(c[0] < b + 1.2 and c[1] > a - 1.2 for a, b in heard) for c in caps]
    if not any(ok): return caps
    i0 = ok.index(True); i1 = len(ok) - 1 - ok[::-1].index(True)
    return caps[i0:i1 + 1]        # only leading/trailing leftovers outside speech go; interior words always stay

def drop_repeated_phrases(words):
    """BiBi Dec 18: a caption phrase that comes again right after itself is shown only once (even 3x+ repeats).
    Only runs of 3 or more words are checked, so short natural repeats such as "no, no" stay.
    BiBi Dec 21: one pass could leave a NEW repeat where the words around a removed copy met, and the final
    check then threw the finished edit away. Passes repeat until nothing changes."""
    out = list(words)
    for _ in range(len(out) // 3 + 2):
        nxt = _drop_repeated_once(out)
        if len(nxt) == len(out):
            break
        out = nxt
    return out

def _drop_repeated_once(words):
    keys = [norm(str(w.get("word", ""))) for w in words]
    out, i, n = [], 0, len(words)
    while i < n:
        drop = 0
        for size in range(min(12, (n - i) // 2), 2, -1):
            a = keys[i:i + size]; b = keys[i + size:i + 2 * size]
            if a == b and all(a) and words[i + size]["t0"] - words[i + size - 1]["t1"] < 3.0:
                drop = size; break
        if drop:
            out.extend(words[i:i + drop])
            # Skip all consecutive duplicate copies of this exact phrase
            j = i + drop
            while j + drop <= n and keys[j:j + drop] == keys[i:i + drop] and words[j]["t0"] - words[j - 1]["t1"] < 3.0:
                j += drop
                log("CAP:rep")
            i = j
        else:
            out.append(words[i])
            i += 1
    return out

def count_repeated_phrases(words):
    """Return number of immediate repeated phrase runs (3+ words within 3.0 s) remaining in words."""
    keys = [norm(str(w.get("word", ""))) for w in words]
    cnt, i, n = 0, 0, len(words)
    while i < n:
        hit = 0
        for size in range(min(12, (n - i) // 2), 2, -1):
            a = keys[i:i + size]; b = keys[i + size:i + 2 * size]
            if a == b and all(a) and words[i + size]["t0"] - words[i + size - 1]["t1"] < 3.0:
                hit = size; break
        if hit:
            cnt += 1; i += 2 * hit
        else:
            i += 1
    return cnt

def drop_dangling_tail(caps, d, tail=0.45):
    """Drop a 1-2 word incomplete fragment that starts in the last ~0.45 s of a dialogue clip right after a
    sentence end or comma (e.g. '... funny.' + 'THAT'S'), so the clip never ends on a dangling half line.
    Never drops when fewer than 3 words would remain."""
    caps = list(caps or [])
    if len(caps) < 4: return caps
    d = float(d)
    for n_ in (1, 2):
        if len(caps) - n_ < 3: continue
        frag, prev = caps[-n_:], caps[-n_ - 1]
        if float(frag[0][0]) < d - tail: continue
        if not re.search(r'[,.?!]["\')\]]*\s*$', str(prev[2]).strip()): continue
        if re.search(r'[.?!]["\')\]]*\s*$', str(frag[-1][2]).strip()): continue
        return caps[:-n_]
    return caps


def dedupe_consecutive_caps(caps):
    """Remove consecutive identical (word, near-identical time) cues before building final caption words."""
    out = []
    for a, b, w in caps:
        if out and norm(str(w)) and norm(str(w)) == norm(str(out[-1][2])) and abs(float(a) - float(out[-1][0])) < 0.15:
            continue
        out.append((a, b, w))
    return out

def trim_dead_silence(arr, sr=16000, max_sil=1.5, lead_pad=0.35, tail_pad=0.55, thresh_db=-40.0):
    """Return (trim_head_sec, trim_tail_sec) if leading/trailing silence exceeds max_sil seconds."""
    if arr is None or len(arr) < int(sr * 0.5):
        return 0.0, 0.0
    hop = max(1, int(sr * 0.05))   # 50 ms frames
    n_fr = len(arr) // hop
    if n_fr < 4:
        return 0.0, 0.0
    frames = arr[: n_fr * hop].reshape(n_fr, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    thr = 10.0 ** (thresh_db / 20.0)
    act = np.where(rms >= thr)[0]
    if len(act) == 0:
        return 0.0, 0.0
    dur = len(arr) / float(sr)
    first_t = float(act[0]) * 0.05
    last_t = float(act[-1] + 1) * 0.05
    head_cut = max(0.0, first_t - lead_pad) if first_t > max_sil else 0.0
    tail_sil = dur - last_t
    tail_cut = max(0.0, tail_sil - tail_pad) if tail_sil > max_sil else 0.0
    return round(head_cut, 2), round(tail_cut, 2)

VOX_MUTE_DB = -45.0

def voice_rms_db(arr):
    """active RMS (dBFS) of 10 ms frames above -60 dB; -99 if nothing audible"""
    a = np.asarray(arr, np.float32).reshape(-1) if arr is not None else np.zeros(0, np.float32)
    hop = 160
    if len(a) < hop: return -99.0
    fr = a[: len(a) // hop * hop].reshape(-1, hop)
    e = np.sqrt((fr ** 2).mean(axis=1))
    e = e[e > 10 ** (-60 / 20)]
    if not len(e): return -99.0
    return round(float(20 * np.log10(np.sqrt((e ** 2).mean()) + 1e-9)), 1)

def _alt_audio_maps(src, cur):
    """other audio tracks of the file, best-ranked first (commentary/description tracks last), excluding the current one"""
    try:
        j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-select_streams", "a", "-of", "json", src],
                                      capture_output=True, text=True, timeout=60).stdout or "{}")
        ast = sorted(j.get("streams") or [], key=R._audio_stream_rank, reverse=True)
        if _esub_src(src):        # BiBi Dec 21: Japanese + ESUB source -> only other Japanese tracks, never Hindi
            from common import audio_is_japanese
            ast = [st for st in ast if audio_is_japanese(st)]
        return [f"0:{st['index']}" for st in ast if f"0:{st['index']}" != cur][:3]
    except Exception:
        return []

def check_block_voice(k, src, st, d, qb=None):
    """Per-block dialogue voice loudness auto-check, run right after the clip is matched/trimmed and BEFORE any video
    rendering, montage cutting or final encode.
    muted vocals stem (< -45 dB) -> auto-fix: raw selected track if it has speech (demucs over-stripped), else another
    audio track of the file. Still muted -> fail fast with retryable 'planned dialogue voice muted' (dlg)."""
    vdb = voice_rms_db(vocals(src, st, d))
    fixed = None
    if vdb < VOX_MUTE_DB:
        raw_db = voice_rms_db(pcm(src, st, d))
        if raw_db >= VOX_MUTE_DB and src not in VOX_RAW:
            VOX_RAW.add(src); fixed = "raw_track"
        else:
            cur = _VOX_MAP.get(src) or R.eng_audio_map(src)
            for alt in _alt_audio_maps(src, cur):
                prev_map, prev_raw = _VOX_MAP.get(src), src in VOX_RAW
                _VOX_MAP[src] = alt; VOX_RAW.discard(src)
                if voice_rms_db(vocals(src, st, d)) >= VOX_MUTE_DB:
                    fixed = "alt_track"; break
                if voice_rms_db(pcm(src, st, d)) >= VOX_MUTE_DB:
                    VOX_RAW.add(src); fixed = "alt_track_raw"; break
                if prev_map is None: _VOX_MAP.pop(src, None)
                else: _VOX_MAP[src] = prev_map
                if prev_raw: VOX_RAW.add(src)
        if fixed:
            vdb = voice_rms_db(vocals(src, st, d)); log("CHK:vox_fix")
    ok = vdb >= VOX_MUTE_DB
    if qb is not None:
        qb["vox_rms_db"] = vdb
        if fixed: qb["vox_fix"] = fixed
    if not ok:
        log("CHK:vox_mute")
        note(stage="vox_check", block=(qb or {}).get("order"), vox_rms_db=vdb)
        raise RuntimeError("planned dialogue voice muted")
    return vdb, fixed

def check_and_fix_scene_cuts(clips, srcs, infos):
    """Stage auto-check on matched dialogue clips: bounds, intro/credits safe-zone check, dead silence (>1.5s) auto-trim."""
    report = {"checked": len(clips), "head_trims": 0, "tail_trims": 0, "safe_zone_warns": 0, "bound_fixes": 0}
    for k, s, m in clips:
        info_k = infos.get(k, (None,))[0] or {}
        src_dur = float((info_k.get("format") or {}).get("duration") or 0.0)
        st = float(m["st"]); en = float(m["en"])
        if st < 0.0:
            st = 0.0; report["bound_fixes"] += 1
        if src_dur > 0.0 and en > src_dur:
            en = src_dur; report["bound_fixes"] += 1
        if src_dur >= 600.0 and (st < 10.0 or en > src_dur - 15.0):
            report["safe_zone_warns"] += 1
            log("CHK:safezone")
        d = en - st
        if d >= 2.5:
            try:
                v = vocals(srcs[k], st, d)
                hc, tc = trim_dead_silence(v, sr=16000)
                if hc > 0.0 and (en - (st + hc)) >= 0.8:
                    st += hc; report["head_trims"] += 1; log("CHK:trim_head")
                if tc > 0.0 and ((en - tc) - st) >= 0.8:
                    en -= tc; report["tail_trims"] += 1; log("CHK:trim_tail")
            except Exception as e:
                note(stage="scene_cut_chk", err=type(e).__name__)
        m["st"] = round(st, 3)
        m["en"] = round(max(st + 0.5, en), 3)
    return report

def mono(caps, dur):
    """chronological, strictly increasing word starts (snap/resync can reorder) so no word ever gets a 0-length slot"""
    out, prev = [], -1.0
    for a, b, w in caps:
        a = max(a, prev + 0.06); b = max(b, a + 0.12)
        if a >= dur - 0.02: a = max(prev + 0.02, dur - 0.1)
        out.append((a, min(max(b, a + 0.08), dur), w)); prev = a
    return out

def align_heard(caption, ws, dur, cues=None, max_gap=1.5):
    """Subtitle wording timed by the words heard in the clip's own audio.
    A caption word that matches a heard word takes that word's time, so the caption shows while that word is
    spoken. Unmatched words keep their place using the matched words around them. If only part of the line
    matches, the subtitle cue times are shifted by the offset measured from the matched words, so no subtitle
    word is dropped and none is placed at an offset subtitle time."""
    from rapidfuzz import fuzz
    a = [norm(w).replace(" ", "") for w in caption]
    b = [str(w[2]) for w in ws]
    if not a or not b: return [], len(a)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    t = [None] * len(a)
    for blk in sm.get_matching_blocks():
        for q in range(blk.size):
            t[blk.a + q] = (ws[blk.b + q][0], ws[blk.b + q][1])
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "replace" and i2 - i1 == j2 - j1:
            for q in range(i2 - i1):
                if fuzz.ratio(a[i1 + q], b[j1 + q]) >= 60:
                    t[i1 + q] = (ws[j1 + q][0], ws[j1 + q][1])
    known = [i for i, x in enumerate(t) if x]
    if not known: return [], len(a)
    # few matches: keep all subtitle words, move the subtitle cue times by the offset of the matched words
    # BiBi Dec 18: when fewer than half of the subtitle words match words heard in the clip,
    # do not use the subtitle file's cue times. Return nothing so the caller captions the heard words.
    if len(known) / len(a) < 0.5:
        return [], len(a) - len(known)
    for i in range(len(a)):
        if t[i]: continue
        prv = max([k for k in known if k < i], default=None)
        nxt = min([k for k in known if k > i], default=None)
        if prv is not None and nxt is not None:
            g0, g1 = t[prv][1], t[nxt][0]
            span = nxt - prv
            step = max(0.0, (g1 - g0)) / span
            st_ = g0 + step * (i - prv - 1)
            t[i] = (st_, max(st_ + 0.1, st_ + step))
        elif prv is not None:
            st_ = t[prv][1] + 0.05 * (i - prv)
            t[i] = (st_, st_ + 0.25)
        else:
            st_ = t[nxt][0] - 0.3 * (nxt - i)
            t[i] = (st_, st_ + 0.25)
    missing = sum(1 for x in t if x is None)
    out = [(max(0.0, x[0]), min(dur, max(x[1], x[0] + 0.1)), w) for x, w in zip(t, caption)
           if x is not None and -0.05 <= x[0] < dur - 0.05]
    return out, missing

def align(caption, ws, dur):
    """subtitle words get whisper times (forced-alignment style), gaps interpolated."""
    a = [norm(w) for w in caption]; b = [w[2] for w in ws]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    t = [None] * len(a)
    for blk in sm.get_matching_blocks():
        for q in range(blk.size): t[blk.a + q] = (ws[blk.b + q][0], ws[blk.b + q][1])
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "replace" and i2 - i1 == j2 - j1:
            for q in range(i2 - i1): t[i1 + q] = (ws[j1 + q][0], ws[j1 + q][1])
    known = [i for i, x in enumerate(t) if x]
    n_interp = len(a) - len(known)
    if not known: return [], n_interp
    for i in range(len(a)):
        if t[i]: continue
        prv = max([k for k in known if k < i], default=None); nxt = min([k for k in known if k > i], default=None)
        if prv is not None and nxt is not None:
            g0, g1 = t[prv][1], t[nxt][0]; span = nxt - prv
            s = g0 + (g1 - g0) * (i - prv - 1 + 0.0) / max(1, span - 1) if span > 1 else g0
            t[i] = (s, s + max(0.12, (g1 - g0) / max(1, span - 1)))
        elif prv is not None:
            s = t[prv][1] + 0.05 * (i - prv); t[i] = (s, s + 0.25)
        else:
            s = t[nxt][0] - 0.3 * (nxt - i); t[i] = (s, s + 0.25)
    out = [(max(0, x[0]), min(dur, max(x[1], x[0] + 0.1)), w) for x, w in zip(t, caption) if -0.05 <= x[0] < dur - 0.05]
    return out, n_interp

def real_dur(p, nominal):
    """actual encoded length of a rendered segment (frame rounding adds up across clips -> audio/caption drift)"""
    try:
        v = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                           "default=nk=1:nw=1", p], text=True, timeout=20).strip())
        return v if 0.5 * nominal < v < 1.5 * nominal + 0.1 else nominal
    except Exception:
        return nominal

def snap_onsets(caps, v, sr=16000, win=0.12):
    """lip-sync: move each caption word start to the real voice onset (vocals energy rise) within +-120 ms of whisper's guess"""
    if v is None or len(v) < sr // 4 or not caps: return caps
    hop = sr // 100
    n = len(v) // hop
    env = np.sqrt(np.mean(v[:n * hop].reshape(n, hop) ** 2, axis=1))
    env = np.convolve(env, np.ones(3) / 3, mode="same")
    rise = np.diff(env, prepend=env[0]); thr = max(1e-4, float(np.percentile(env, 60)) * 0.5)
    out, prev_end = [], 0.0
    for a, b, w in caps:
        i0, i1 = max(0, int((a - win) * 100)), min(n - 1, int((a + win) * 100))
        na = a
        if i1 > i0:
            seg = rise[i0:i1 + 1]; j = int(np.argmax(seg))
            if seg[j] > 0 and env[i0 + j] > thr: na = (i0 + j) / 100.0
        na = max(na, prev_end - 0.02)
        nb = max(na + 0.1, b + (na - a) * 0.5)
        out.append((na, nb, w)); prev_end = na
    return out

# BiBi Dec 20 (sync fix): the second pass (base.en) is only a cross-check. Measured against true word onsets it
# hears words a steady ~0.25-0.3 s early and a lone short word ("i", "you") can match the wrong place, so its
# times are never copied onto the captions as they are. It may only move a caption word that is clearly
# misplaced, after its own constant lead/lag is taken out.
RESYNC_MAX_DEV = 0.5      # a caption word further than this from the (bias-free) second pass is misplaced
RESYNC_MAX_MOVE = 2.0     # a bigger disagreement means one of the passes is broken there: keep the caption time
HEARD_WORD_MAX = 1.0      # a heard word longer than this was stretched over silence; its start is not reliable
BLOCK_DRIFT_MIN = 0.6     # a whole clip offset smaller than this is model timing bias, not caption drift

def _ref_words(src, st, d):
    pre = min(1.5, st)
    return [(a - pre, b - pre, w) for a, b, w in src_words(src, st - pre, d + 3.0, "base.en") if -0.3 <= a - pre <= d]

def _anchor_offsets(caps, ws):
    """caption index -> (heard start - caption start), only from words matched in runs of 2+ words or from one
    longer word (4+ letters); a single short word matched alone is too often the same word somewhere else.
    A heard word stretched over more than HEARD_WORD_MAX (whisper pulls the first word after a pause back into
    the silence before it) gives no anchor."""
    a = [norm(str(w)) for _, _, w in caps]; b = [norm(str(x[2])) for x in ws]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False); off = {}
    for blk in sm.get_matching_blocks():
        if blk.size == 0 or (blk.size == 1 and len(a[blk.a]) < 4): continue
        for q in range(blk.size):
            h = ws[blk.b + q]
            if h[1] - h[0] > HEARD_WORD_MAX: continue
            off[blk.a + q] = h[0] - caps[blk.a + q][0]
    return off

def resync(src, st, d, caps):
    """lip-sync guard: a second transcription pass checks every caption word. Its constant offset (median over the
    matched words) is its own timing bias and is removed; a caption word still more than RESYNC_MAX_DEV away
    from it is misplaced and takes the bias-free heard time. Every other word keeps its time."""
    try:
        if not caps: return caps
        ws = _ref_words(src, st, d)
        if not ws: return caps
        off = _anchor_offsets(caps, ws)
        if len(off) < 3:
            QA.setdefault("resync", []).append({"n": len(caps), "matched": len(off), "moved": 0})
            return caps
        bias = statistics.median(off.values())
        out, moved, prev = [], 0, -1.0
        for i, (a, b, w) in enumerate(caps):
            r = off.get(i)
            if r is not None and RESYNC_MAX_DEV < abs(r - bias) <= RESYNC_MAX_MOVE:
                o = r - bias; moved += 1
                na = max(0.0, a + o, prev + 0.06); nb = max(na + 0.12, b + o)
                out.append((na, min(nb, d), w))
            else:
                out.append((a, b, w))
            prev = out[-1][0]
        QA.setdefault("resync", []).append({"n": len(caps), "matched": len(off), "moved": moved,
                                            "bias_ms": round(bias * 1000),
                                            "med_ms": round(statistics.median([abs(r - bias) for r in off.values()]) * 1000)})
        return out
    except Exception as e:
        note(stage="resync", err=f"{type(e).__name__}: {str(e)[:120]}"); return caps

def _sync_offsets(src, st, d, caps):
    try:
        return list(_anchor_offsets(caps, _ref_words(src, st, d)).values())
    except Exception as e:
        note(stage="sync", err=type(e).__name__); return []

def sync_check(src, st, d, caps):
    """independent second pass -> median |caption start - spoken start| in ms after removing that pass's own
    constant offset (so it measures how far single words/lines sit from the speech, not the model's bias)"""
    off = _sync_offsets(src, st, d, caps)
    if not off: return (None, 0)
    bias = statistics.median(off)
    return (round(statistics.median([abs(r - bias) for r in off]) * 1000), len(off))

def realign_if_drift(src, st, d, caps, max_drift_ms=250):
    """whole-clip drift fix: if every caption sits more than BLOCK_DRIFT_MIN away from the speech (the clip's
    captions belong to another moment), shift them onto the spoken words. A smaller constant offset is the second
    pass's own timing bias and never moves the captions. Returns (caps, med_ms, n, fixed, bias_ms)."""
    off = _sync_offsets(src, st, d, caps)
    if len(off) < 3:
        med, nm = sync_check(src, st, d, caps)
        return caps, med, nm, False, None
    bias = statistics.median(off)
    med = round(statistics.median([abs(r - bias) for r in off]) * 1000)
    if abs(bias) < BLOCK_DRIFT_MIN:
        return caps, med, len(off), False, round(bias * 1000)
    try:
        shifted = [(max(0.0, ca + bias), min(d, max(ca + bias + 0.12, cb + bias)), cw) for ca, cb, cw in caps]
        shifted = mono(shifted, d)
        try:
            shifted = mono(snap_onsets(shifted, vocals(src, st, d)), d)
        except Exception:
            pass
        off2 = _sync_offsets(src, st, d, shifted)
        if len(off2) >= 3 and abs(statistics.median(off2)) < abs(bias):
            log("CHK:sync_fix")
            b2 = statistics.median(off2)
            return shifted, round(statistics.median([abs(r - b2) for r in off2]) * 1000), len(off2), True, round(b2 * 1000)
    except Exception as e:
        note(stage="sync_fix", err=type(e).__name__)
    return caps, med, len(off), False, round(bias * 1000)

# ---------------- faces / shots / windows ----------------
_FD = None
def detect(img):
    global _FD
    import cv2
    h, w = img.shape[:2]
    if _FD is None: _FD = cv2.FaceDetectorYN.create(YUNET, "", (w, h), 0.6, 0.3, 5000)
    _FD.setInputSize((w, h))
    _, f = _FD.detect(img)
    return [] if f is None else [tuple(float(v) for v in r[:4]) for r in f if r[14] >= 0.6]

_RECT = {}
def content_rect(src, start, dur, sw, sh):
    """one picture rect per source: row variance over 16 frames across the film (graded bars are flat, not pure black),
    cross-checked with cropdetect; every clip of the source uses the same rect -> same box, no bars, no side gaps."""
    if src in _RECT: return _RECT[src]
    try:
        import cv2
        try: L_ = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", src], text=True, timeout=30).strip())
        except Exception: L_ = 0.0
        ts_ = [L_ * (k + 0.5) / 16 for k in range(16)] if L_ > 120 else [start + dur * k / 6 for k in range(6)]
        acc = None; aw = 480; ah = max(2, int(round(sh * aw / sw / 2)) * 2)
        for t in ts_:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0, t):.2f}", "-i", src, "-frames:v", "1", "-vf", f"scale={aw}:{ah}",
                                  "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=60).stdout
            if len(raw) < aw * ah: continue
            f = np.frombuffer(raw[:aw * ah], np.uint8).reshape(ah, aw).astype(np.float32)
            r_ = f.std(axis=1); acc = r_ if acc is None else np.maximum(acc, r_)
        if acc is not None:
            ys = np.where(acc > 6)[0]
            if len(ys):
                y0, y1 = int(ys.min() * sh / ah), int((ys.max() + 1) * sh / ah)
                y0 = (y0 + 3) // 2 * 2; y1 = (y1 - 2) // 2 * 2; ch = y1 - y0
                if sh * 0.5 < ch < sh - 12:
                    _RECT[src] = (sw, ch, 0, y0); return _RECT[src]
                if ch >= sh - 12:
                    _RECT[src] = (sw, sh, 0, 0); return _RECT[src]
    except Exception as e:
        note(stage="rect", err=type(e).__name__)
    _RECT[src] = _content_rect_cd(src, start, dur, sw, sh); return _RECT[src]

def _content_rect_cd(src, start, dur, sw, sh):
    r = subprocess.run(["ffmpeg", "-ss", f"{start:.2f}", "-i", src, "-t", f"{min(dur, 6):.2f}", "-vf", "cropdetect=limit=20:round=2:reset=0",
                        "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=120).stderr
    m = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", r)
    if m:
        cw, ch, cx, cy = (int(x) for x in m[-1])
        if ch < sh - 12 and ch > sh * 0.5: return (sw, ch, 0, cy)
    return (sw, sh, 0, 0)

def analyse(src, start, dur, rect):
    """sample 5 fps: shot cuts + faces (in content coords)"""
    import cv2
    cw, ch, cx, cy = rect; aw = 640; ah = int(ch * aw / cw) // 2 * 2
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", src, "-t", f"{dur:.3f}", "-vf",
                          f"crop={cw}:{ch}:{cx}:{cy},fps=5,scale={aw}:{ah}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         capture_output=True, timeout=300).stdout
    n = len(raw) // (aw * ah * 3); fr = np.frombuffer(raw[:n * aw * ah * 3], np.uint8).reshape(n, ah, aw, 3)
    sc = cw / aw; samples = []; cuts = [0.0]; prev = None
    for i in range(n):
        hsv = cv2.cvtColor(fr[i], cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256]); cv2.normalize(hist, hist)
        if prev is not None and cv2.compareHist(prev, hist, cv2.HISTCMP_CORREL) < 0.55: cuts.append(i / 5.0)
        prev = hist
        samples.append((i / 5.0, [(x * sc, y * sc, w * sc, h * sc) for x, y, w, h in detect(fr[i])]))
    cuts = [c for k, c in enumerate(cuts) if k == 0 or c - cuts[k - 1] >= 0.6]
    shots = [(c, cuts[k + 1] if k + 1 < len(cuts) else dur) for k, c in enumerate(cuts)]
    return shots, samples

def track_x(samples, a, b, sc, cws, W=CW):
    """smoothed left-edge keyframes [(t_rel, x_left)] (scaled px) following the main face; headroom handled by full height"""
    pts = []
    for t, ff in samples:
        if not (a <= t < b): continue
        if ff:
            lo = min(f[0] - 0.2 * f[2] for f in ff) * sc; hi = max(f[0] + 1.2 * f[2] for f in ff) * sc
            if hi - lo + 0.1 * W <= W: c = (lo + hi) / 2
            else:
                big = max(ff, key=lambda f: f[2] * f[3]); c = (big[0] + big[2] / 2) * sc
            pts.append([t - a, c])
        else: pts.append([t - a, None])
    known = [p_[1] for p_ in pts if p_[1] is not None]
    if not known: return [(0.0, (cws - W) / 2)], False
    last = None
    for p_ in pts:
        if p_[1] is not None: last = p_[1]
        elif last is not None: p_[1] = last
    nxt = None
    for p_ in reversed(pts):
        if p_[1] is not None: nxt = p_[1]
        else: p_[1] = nxt
    c = np.array([p_[1] for p_ in pts], float)
    k = 5; pad = np.pad(c, (k // 2, k // 2), mode="edge"); c = np.array([np.median(pad[i:i + k]) for i in range(len(c))])
    sm = c.copy()
    for i in range(1, len(sm)): sm[i] = 0.55 * sm[i - 1] + 0.45 * c[i]
    held = sm[0]; out = []
    for i, v in enumerate(sm):
        if abs(v - held) > 0.04 * W: held = v
        step = 0.30 * W * 0.2
        prev = out[-1] if out else held
        out.append(prev + max(-step, min(step, held - prev)))
    kf = [(pts[i][0], float(min(max(out[i] - W / 2, 0), cws - W))) for i in range(len(out))]
    kf = kf[::2] + ([kf[-1]] if (len(kf) - 1) % 2 else [])
    return kf, True

def x_expr(kf):
    if len(kf) == 1: return f"{kf[0][1]:.1f}"
    e = f"{kf[0][1]:.1f}"
    for (t0, x0), (t1, x1) in zip(kf, kf[1:]):
        if t1 - t0 < 1e-3 or abs(x1 - x0) < 0.5: continue
        e += f"+({x1 - x0:.1f})*clip((t-{t0:.2f})/{t1 - t0:.2f},0,1)"
    return e

def x_at(kf, t):
    if t <= kf[0][0]: return kf[0][1]
    for (t0, x0), (t1, x1) in zip(kf, kf[1:]):
        if t0 <= t <= t1: return x0 + (x1 - x0) * (t - t0) / max(1e-3, t1 - t0)
    return kf[-1][1]

XF_SEC = 0.30   # crossfade length (music_only shot transitions)

def box_segment(src, start, dur, sw, sh, mode, focus, L, grade, sharp, out, tag, push=False, ramp=False,
                slow=1.0, zoom="none", fx="none", tail=0.0):
    slow = float(slow or 1.0)
    if tail or slow < 0.999 or zoom in ("in", "out") or fx in ("strobe", "chroma"):
        return _fx_segment(src, start, dur, sw, sh, L, grade, sharp, out, slow, zoom or "none", fx or "none", tail)
    return _box_segment(src, start, dur, sw, sh, mode, focus, L, grade, sharp, out, tag, push, ramp)

def _fx_segment(src, start, dur, sw, sh, L, grade, sharp, out, slow, zoom, fx, tail):
    """music_only shot with per-shot FX. Output length = dur (+ tail frames kept for a crossfade into the next shot).
    Full-width landscape letterbox like _box_segment: the picture is fitted, never cropped; zoom is a centred <=5% push."""
    bw, bh = L["bw"], L["bh"]
    out_len = dur + tail
    src_len = out_len * slow + 0.05
    rect = content_rect(src, start, src_len, sw, sh); cw, ch, cx, cy = rect
    grade = grade + auto_lift(src, start, src_len, f"crop={cw}:{ch}:{cx}:{cy}{grade}")
    base = (f"crop={cw}:{ch}:{cx}:{cy},scale={bw}:{bh}:flags=lanczos:force_original_aspect_ratio=decrease,"
            f"pad={bw}:{bh}:(ow-iw)/2:(oh-ih)/2:black,setsar=1{grade},unsharp=5:5:{sharp:.2f}:5:5:0.0")
    N = max(1, int(round(out_len * FPS)))
    post = ""
    if zoom in ("in", "out"):
        pr = f"(on/{max(1, N - 1)})" if zoom == "in" else f"(1-on/{max(1, N - 1)})"
        post += (f",zoompan=z='1+0.05*{pr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={bw}x{bh}:fps={FPS}")
    if fx == "strobe":     # brief white strobe pulses through the shot (buildup before the drop)
        post += ",eq=brightness='if(lt(mod(t,0.16),0.045),0.45,0)':eval=frame"
    elif fx == "chroma":   # chromatic aberration burst at the shot start
        post += ",rgbashift=rh=14:bh=-14:rv=4:bv=-4:edge=smear,rgbashift=rh=0:bh=0:enable='gte(t,0.22)'"
    speed = f"setpts=PTS/{slow:.4f}," if slow < 0.999 else ""
    smooth = f"minterpolate=fps={FPS}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1," if slow < 0.999 else ""
    def vf(sm):
        return f"{base},{sm}{speed}fps={FPS}{post},trim=end_frame={N},setpts=PTS-STARTPTS,fps={FPS},format=yuv420p"
    cmd = lambda sm: ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{src_len:.3f}", "-i", src, "-vf", vf(sm),   # -t = input length
                      "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out]
    try:
        run(cmd(smooth))
        if not os.path.exists(out) or os.path.getsize(out) < 1000: raise RuntimeError("empty")
    except Exception:
        log("FX:mi:fb"); run(cmd(""))     # plain frame repeat slow-mo fallback
    return [{"t0": 0.0, "t1": dur, "x": 0, "w": bw, "kind": "landscape", "faces": 0, "cut_faces": 0,
             "map": (0, 1.0, 0, 0), "samples": []}]

def _box_segment(src, start, dur, sw, sh, mode, focus, L, grade, sharp, out, tag, push=False, ramp=False):
    """one source span -> full box video. fullscreen: face-tracked 9:16 fill (no bands). landscape: full 16:9 width."""
    bw, bh = L["bw"], L["bh"]
    rect = content_rect(src, start, dur, sw, sh); cw, ch, cx, cy = rect
    shots, samples = analyse(src, start, dur, rect)
    parts, info = [], []
    for k, (a, b) in enumerate(shots):
        p = os.path.join(WORK, f"{tag}_{k}.mp4"); parts.append(p)
        sm = [(t, ff) for t, ff in samples if a <= t < b]
        D = max(0.4, b - a)
        post = ""
        g_shot = grade + auto_lift(src, start + a, b - a, f"crop={cw}:{ch}:{cx}:{cy}{grade}")
        if push: post += f"scale=w='trunc(iw*(1+0.05*t/{D:.2f})/2)*2':h='trunc(ih*(1+0.05*t/{D:.2f})/2)*2':eval=frame,crop={bw}:{bh},"
        if ramp: post += f"setpts='{D:.3f}*pow(T/{D:.3f},0.6)/TB',"
        if mode == "zoom_crop":
            sc = bh / ch; cws = cw * sc
            kf, tracked = track_x(samples, a, b, sc, cws)
            xe = x_expr(kf)
            vf = (f"crop={cw}:{ch}:{cx}:{cy},scale=-2:{bh}:flags=bicubic,crop={bw}:{bh}:x='{xe}':y=0:exact=1,setsar=1{g_shot},"
                  f"unsharp=5:5:{sharp:.2f}:5:5:0.0,{post}fps={FPS},format=yuv420p")
            fs = []; cut_n = 0; mapped = []
            for t, ff in sm:
                xl = x_at(kf, t - a); bf = []
                for f in ff:
                    x0 = f[0] * sc - xl; bf.append((x0, f[1] * sc, f[2] * sc, f[3] * sc))
                    if x0 < 0 or x0 + f[2] * sc > bw: cut_n += 1
                mapped.append((t, bf))
            nf = sum(len(ff) for _, ff in sm)
            info.append({"t0": a, "t1": b, "x": 0, "w": bw, "kind": "fullscreen_tracked" if tracked else "fullscreen_center", "faces": nf,
                         "cut_faces": cut_n, "map": (0, 1.0, 0, 0), "samples": mapped})
        else:
            sc = max(bw / cw, bh / ch)
            vf = (f"crop={cw}:{ch}:{cx}:{cy},scale={bw}:{bh}:flags=lanczos:force_original_aspect_ratio=decrease,"
                  f"pad={bw}:{bh}:(ow-iw)/2:(oh-ih)/2:black,setsar=1{g_shot},unsharp=5:5:{sharp:.2f}:5:5:0.0,{post}fps={FPS},format=yuv420p")
            mapped = [(t, [(f[0] * sc, f[1] * sc, f[2] * sc, f[3] * sc) for f in ff]) for t, ff in sm]
            info.append({"t0": a, "t1": b, "x": 0, "w": bw, "kind": "landscape", "faces": sum(len(ff) for _, ff in sm), "cut_faces": 0,
                         "map": (0, 1.0, 0, 0), "samples": mapped})
        run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start + a:.3f}", "-i", src, "-t", f"{b - a:.3f}", "-vf", vf,
             "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out if len(shots) == 1 else p])
    if len(shots) > 1:
        R.assemble(parts, out)
        for p in parts: os.remove(p)
    return info

COLORS = {"red": (255, 59, 92), "green": (34, 197, 94), "gold": (250, 204, 21), "yellow": (250, 204, 21), "cyan": (34, 211, 238),
          "blue": (56, 189, 248), "orange": (255, 140, 0), "pink": (255, 105, 180), "purple": (168, 85, 247), "white": (255, 255, 255)}
def _rgb(c):
    c = (c or "gold").strip().lower()
    if c in COLORS: return COLORS[c]
    m = re.fullmatch(r"#?([0-9a-f]{6})", c)
    return tuple(int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)) if m else COLORS["gold"]

def _recolor(path, cap):
    """white base words with black outline; ONLY Gemini's highlight_words get bright colours (uppercase everywhere)"""
    hl = {norm(w): _rgb((cap.get("highlight_colors") or {}).get(w.upper(), "gold" if not (cap.get("highlight_colors") or {}) else "gold"))
          for w in cap.get("highlight_words", [])}
    txt = open(path).read()
    def fix(m):
        fs, w = int(m.group(1)), m.group(3)
        k = norm(w)
        if k in hl:
            r, g, b = hl[k]; return f"{{\\fs{min(62, max(fs, 50))}\\1c&H00{b:02X}{g:02X}{r:02X}&}}{w}"
        return f"{{\\fs{40}\\1c&H00FFFFFF&}}{w}"
    txt = re.sub(r"\{\\fs(\d+)\\1c&H([0-9A-Fa-f]{8})&\}([^\s\\{]+)", fix, txt)
    txt = re.sub(r"^(Style: [^,]+,[^,]+,\d+,[^,]+,[^,]+,[^,]+,[^,]+,)0,", r"\g<1>-1,", txt, flags=re.M)
    open(path, "w").write(txt)

SPOKEN_CTX_PAD = 8.0      # seconds of the same source before/after the cut, used only as recognition context
SPOKEN_SURE = 0.6         # a heard word at least this confident is not re-checked with context


def _spoken_context_words(src, st, d):
    """Real transcription passes over this cut plus surrounding seconds of the same source (context can make a
    word clear that the cut alone leaves uncertain). -> list of passes, each clip-relative and cut to the clip."""
    st, d = float(st), float(d)
    pre = min(SPOKEN_CTX_PAD, max(0.0, st))
    out = []
    for vad in (False, True):
        try:
            ws = words_of(vocals(src, st - pre, pre + d + SPOKEN_CTX_PAD), "small.en", vad)
        except Exception as e:
            note(stage="cap_spoken_ctx", err=type(e).__name__); ws = []
        out.append([(a - pre, b - pre, w_) for a, b, w_ in ws if -0.05 <= a - pre < d - 0.05])
    return out


def _merge_context_heard(heard, passes):
    """A heard word the clip pass was unsure of takes the spelling and confidence of the surest context pass
    word at the same time, but only when the confident context passes agree on that spelling."""
    out = []
    for a, b, w in heard:
        p = getattr(w, "prob", None)
        if p is None or float(p) >= SPOKEN_SURE:
            out.append((a, b, w)); continue
        mid = (float(a) + float(b)) / 2.0
        found = []
        for ps in passes:
            hit = [x for x in ps if float(x[0]) - 0.05 <= mid <= float(x[1]) + 0.05]
            if len(hit) == 1 and getattr(hit[0][2], "prob", None) is not None:
                found.append(hit[0])
        sure = [x for x in found if float(x[2].prob) >= SPOKEN_SURE]
        if not sure:
            out.append((a, b, w)); continue
        keys = {norm(str(getattr(x[2], "raw", "") or x[2])).replace(" ", "") for x in sure}
        if len(keys) != 1:
            out.append((a, b, w)); continue
        best = max(sure, key=lambda x: float(x[2].prob))
        if float(best[2].prob) <= float(p):
            out.append((a, b, w)); continue
        x = _copy_word(best[2])
        out.append((a, b, x))
    return out


def spoken_caption_words(src, st, d, caps, tag):
    """English audio: a caption word (subtitle wording) is replaced by the word actually spoken only when a real
    transcription pass of this clip's own audio clearly hears a different word there, bracketed by matching words,
    confidently, and the audio supports the subtitle word clearly less (see srt_caps.prefer_heard_words).
    Mishears, spelling/inflection variants, split words, unheard words and low-confidence words keep the subtitle."""
    try:
        if not caps or float(d) <= 0.3:
            return caps
        heard = []
        for vad in (True, False):
            try:
                heard = [(a, b, w_) for a, b, w_ in src_words(src, st, d, vad=vad) if -0.05 <= a < float(d) - 0.05]
            except Exception:
                heard = []
            if heard:
                break
        if heard and all(getattr(w_, "prob", None) is None for _a, _b, w_ in heard):
            # saved words from an earlier render carry no confidence: listen to this clip again
            try:
                fresh = [(a, b, w_) for a, b, w_ in words_of(vocals(src, st, d), "small.en", True) if -0.05 <= a < float(d) - 0.05]
                if fresh:
                    heard = fresh
            except Exception as e:
                note(stage="cap_spoken_prob", err=type(e).__name__)
        if not heard:
            return caps
        if any(getattr(w_, "prob", None) is not None and float(w_.prob) < SPOKEN_SURE for _a, _b, w_ in heard):
            heard = _merge_context_heard(heard, _spoken_context_words(src, st, d))
        import srt_caps as SC
        supports = {}
        try:
            txt = " ".join(str(w) for _a, _b, w in caps)
            aw = forced_align(vocals(src, st, d), txt)
            if len(aw) == len(caps):
                for i, x in enumerate(aw):
                    supports[i] = float(x[3])
        except Exception as e:
            note(stage="cap_spoken_align", err=type(e).__name__)
        idx = {id(c): i for i, c in enumerate(caps)}
        def support(a, b, w):
            for i, c in enumerate(caps):
                if c[0] == a and c[1] == b and c[2] == w and i in supports:
                    return supports[i]
            return None
        new, n_ = SC.prefer_heard_words(caps, heard, support=support if supports else None)
        if n_:
            new = mono(dedupe_consecutive_caps(new), float(d))
            QA.setdefault("caption_spoken_words", []).append({"block": tag, "spans": n_})
            log("CAP:spoken")
            return new
        return caps
    except Exception as e:
        note(stage="cap_spoken", err=type(e).__name__)
        return caps


def srt_caps_for_cut(L, st, d, heard, tag, origin):
    """BiBi Dec 20: caption words = the English subtitle's own words whenever a real subtitle exists (speech
    recognition only times them; unheard subtitle lines keep their own cue time, so no spoken line is dropped).
    -> clip-relative caps, or None (no real subtitle / no subtitle words in this cut / subtitle not this audio)."""
    if not L or origin not in R.REAL_SUB_ORIGINS:
        return None
    try:
        import srt_caps as SC
        new, inf = SC.srt_caption(L, st, d, heard)
    except Exception as e:
        note(stage="srt_caps", err=f"{type(e).__name__}: {str(e)[:200]}"); return None
    QA.setdefault("srt_caps", []).append({"block": tag, **inf})
    if not new:
        return None
    log("CAP:srt")
    return mono(new, d)


def make_hook(plan):
    """White top hook bar + bold black savage hook from plan layout.top_bar_text -> (png, height) or (None, 0)."""
    th = plan.get("top_hook") or {}
    if not str(th.get("text") or "").strip():
        return None, 0
    try:
        import top_hook
        png, _x, _y, hh = top_hook.make_box(str(th["text"]).strip(), th.get("style") or "white_box_above_video", 0, 0, CW,
                                           os.path.join(WORK, "tophook.png"), gap=0, y_abs=0)
        return png, int(hh)
    except Exception as e:
        note(stage="top_hook", err=f"{type(e).__name__}: {str(e)[:200]}"); log("TH:x"); return None, 0


def overlay_chain(L, hook_png, hh, lg, first_input=2, src="c2"):
    """ffmpeg inputs + filter text that put the hook bar on top of the video box (its bottom edge touching the
    picture's top edge, never over the picture) and the corner logo inside the picture. -> (inputs, filters, label)"""
    ins, f, cur, n = [], "", src, first_input
    if hook_png:
        hy = 0 if L["full"] else L["by"] - hh
        ins += ["-loop", "1", "-i", hook_png]; f += f"[{cur}][{n}:v]overlay=0:{hy}:shortest=1[{cur}h];"; cur += "h"; n += 1
        QA.setdefault("layout", {})["hook"] = [0, hy, CW, hh, "gap_to_video_px", 0]; log("TH:ok")
    if lg:
        ins += ["-i", lg["png"]]; f += f"[{cur}][{n}:v]overlay={lg['x']}:{lg['y']}:format=auto[{cur}l];"; cur += "l"; n += 1
    return ins, f, cur


def logo_spec(L, tl):
    """BiBi Dec 20 (approved preview): small extra-transparent SKYWALKER mark, bottom-left INSIDE the landscape
    picture. -> {"png", "x", "y", "w", "h", "clear"} in canvas px, or None (SKY_LOGO=0 or any error)."""
    if os.environ.get("SKY_LOGO", "1") == "0":
        return None
    try:
        import logo_mark as LM
        png = os.path.join(WORK, "sky_mark.png"); w, h = LM.make(png, CW)
        bx, by, bh = L["bx"], L["by"], L["bh"]
        pb = by + bh
        if not L["full"]:
            import kw_caps as KW
            r0, r1 = KW.pic_rows(tl, bh)
            if r1 >= bh * KW.BOTTOM_BAND_MIN: pb = by + r1      # scope film: corner of the real picture, not the bar
        x, y = LM.position(bx, pb, w, h, CW)
        spec = {"png": png, "x": x, "y": y, "w": w, "h": h, "clear": LM.caption_side_clear(bx, x, w, CW)}
        QA.setdefault("layout", {})["logo"] = [x, y, w, h]; log("LG:ok")
        return spec
    except Exception as e:
        note(stage="logo", err=f"{type(e).__name__}: {str(e)[:200]}"); return None


def auto_lift(src, start, dur, vf_pre):
    """BiBi Dec 20: extra filter that brightens a dark/muddy shot (measured after crop + grade), '' for normal shots."""
    try:
        import auto_light as AL
        y = AL.mean_luma(src, start, dur, vf_pre)
        f = AL.dark_lift(y) if y is not None else ""
        if f:
            QA.setdefault("auto_light", []).append({"t": round(float(start), 2), "y": round(y, 1), "filter": f.strip(",")}); log("AL:lift")
        return f
    except Exception as e:
        note(stage="auto_light", err=type(e).__name__); return ""


def _center_place(tw, th, lay, faces, locked=None):
    """captions centred, in the LOWER part of the picture (BiBi rule): lowest slot first, never over a face"""
    import dialogue_caps as D
    px, py, pw, ph = (int(lay[k]) for k in ("plate_x", "plate_y", "plate_w", "plate_h"))
    tw = min(tw, pw - 20)
    cands = [py + ph * 0.92]     # BiBi Dec 20: bottom band only, never moved up onto faces
    best = None
    for cy in cands:
        box = (int(px + (pw - tw) / 2), int(min(max(cy - th / 2, py), py + ph - th)), int(tw), int(th))
        hb = D._hit_box(box)
        ov = sum(D._overlap(hb, tuple(f)) for f in faces)
        if best is None or ov < best[0]: best = (ov, box)
        if ov == 0: break
    return best[1], "center"

# ---------------- main build ----------------
# BiBi Dec 18: user asks -> song bed clearly audible under dialogue from 0 s (+5 dB, ducking kept), montage max 12-15 s,
# quiet after the last spoken line max ~3 s, then straight into the montage with a smooth (not sudden) song rise.
BED_BOOST_DB = 5.0          # added to the plan's dialogue-bed level (old bed felt too low, montage entry felt like a shock)
SPEECH_OVER_MUSIC_DB = 3.6  # speech RMS stays >= this much above the ducked bed (BiBi Dec 24: 5.0 -> 3.6)
MON_MAX, MON_DEF = 15.0, 13.0
MON_MAX_MUSIC_ONLY, MON_DEF_MUSIC_ONLY = 60.0, 20.0
HOLD_DEF, HOLD_MAX = 1.5, 2.0  # BiBi Dec 18: clip ends 1-2 s after the last planned line, then straight into the montage
LEAD_MAX, LEAD_PAD = 1.0, 0.7  # clip starts ~0.7 s (max 1 s) before the first spoken word
GAP_MAX = 3.5                 # a silent gap longer than this between two lines is tightened out
PLAN_COVER_MIN = 0.5          # >= half of the planned words must really be heard in the cut clip (whisper)
RISE_SEC = 1.6              # song glides from the steady medium bed to full over this long right before the montage
# BiBi Dec 18: NO ducking under speech any more (user: ducking sounds awful) -> one steady medium bed until the montage.

def _join_fx(meta, out):
    """Join planned music_only shots keeping the planned timeline: 'flash' = short white flash on the incoming shot,
    'crossfade' = dissolve using the tail frames rendered past the outgoing shot's end. Output length = sum of shot lengths."""
    ins, fc, labels = [], [], []
    for i, m_ in enumerate(meta):
        ins += ["-i", m_["path"]]
        n = max(1, int(round(m_["dur"] * FPS)))
        nt = n + (int(round(m_["tail"] * FPS)) if m_["tail"] else 0)   # keep the tail frames rendered for a crossfade
        f = f"[{i}:v]fps={FPS},setpts=PTS-STARTPTS,trim=end_frame={nt},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop={nt},trim=end_frame={nt},setpts=PTS-STARTPTS"
        if i > 0 and m_["transition"] == "flash":
            f += ",fade=t=in:st=0:d=0.12:color=white"
        fc.append(f + f",fps={FPS},format=yuv420p[s{i}]")
        labels.append(f"[s{i}]")
    cur = labels[0]; acc = meta[0]["dur"] + meta[0]["tail"]
    for i in range(1, len(meta)):
        o = f"[j{i}]"
        if meta[i]["transition"] == "crossfade" and meta[i - 1]["tail"]:
            fc.append(f"{cur}{labels[i]}xfade=transition=fade:duration={XF_SEC}:offset={meta[i]['t0']:.3f},fps={FPS}{o}")
            acc = meta[i]["t0"] + meta[i]["dur"] + meta[i]["tail"]
        else:
            fc.append(f"{cur}{labels[i]}concat=n=2:v=1:a=0,fps={FPS}{o}")
        cur = o
    total = sum(m_["dur"] for m_ in meta)
    fc.append(f"{cur}trim=end={total:.3f},setpts=PTS-STARTPTS,fps={FPS},format=yuv420p[vout]")
    run(["ffmpeg", "-y", "-v", "error", *ins, "-filter_complex", ";".join(fc), "-map", "[vout]", "-an",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", out])

def build(srcs, song, plan, cat_entry, out_path):
    _xc = exact_cuts_of(plan)
    if _xc:
        return build_exact(srcs, song, plan, cat_entry, out_path, _xc)
    QA.update({"blocks": [], "sync": [], "faces": {}, "layout": {}, "audio": {}, "checks": {}})
    audio = plan.get("audio") or {}
    dlg_db = min(-4.0, max(-12.0, float(audio.get("dialogue_db", -12))) + BED_BOOST_DB); mon_db = float(audio.get("montage_db", -3))
    lang_free = R.is_language_free(plan)          # music_only / language_free / no dialogue lines -> any audio language
    has_dlg = any(str((s_ or {}).get("dialogue_start_text") or "").strip() for s_ in (plan.get("scenes") or []) if isinstance(s_, dict))
    music_only = lang_free and not has_dlg         # dialogue-free edit: cut planned scenes + song, no dialogue checks
    VOX_RAW.clear(); _VOX_MAP.clear(); SUB_MODE.clear()
    effects = set(plan.get("effects") or [])
    mode = "zoom_crop" if plan.get("frame_mode") == "zoom_crop" else "letterbox"
    L = layout_for(mode)
    QA["layout"] = {"mode": "fullscreen" if mode == "zoom_crop" else "landscape"}
    infos, subs = {}, {}
    audio_tracks = {}
    for k, p in srcs.items():
        info, w, h = R.probe(p)
        if not (h >= 700 or w >= 1200): log("Q:low"); raise RuntimeError("low res")
        infos[k] = (info, w, h)
        if not lang_free:
            try:
                audio_tracks[k] = R.verify_english_audio(p, require_english=True, info=info)
            except R.NoEnglishAudioError:
                # BiBi Dec 21: anime may use the Japanese track + the file's English soft subtitles (never Hindi)
                jm_ = R.jpn_esub_audio_map(p, info, plan)
                if not jm_: raise
                audio_tracks[k] = jm_; SUB_MODE[p] = "jpn_esub"
        else:
            audio_tracks[k] = R.eng_audio_map(p)          # any language is fine: no spoken-language probe
    QA["checks"]["audio"] = {"ok": True, "language_free": lang_free, "tracks": audio_tracks,
                             "jpn_esub": sorted(k_ for k_, p_ in srcs.items() if _esub_src(p_))}
    if lang_free: log("A:free")
    log("Q:ok")
    def key(ep): return str(ep) if (ep is not None and str(ep) in srcs) else ("main" if "main" in srcs else next(iter(srcs)))
    SRC_KEY_OF.clear()
    for _k0, _p0 in srcs.items(): SRC_KEY_OF[_p0] = _k0
    def subs_of(k):
        if k not in subs and _esub_src(srcs[k]):
            cin_ = CACHE_IN.get(k) or {}
            if cin_.get("subs") and cin_.get("subs_origin") == "embedded" and cin_.get("src_fp") and cin_.get("src_fp") == SRC_FP.get(srcs[k]):
                subs[k] = [(float(a), float(b), str(t)) for a, b, t in cin_["subs"]]; log("VC:subs")
            else:
                subs[k] = R.get_subs(srcs[k], infos[k][0], plan, k, allow_whisper=False, embedded_stream=True, embedded_only=True)
            sub_origin[k] = "embedded" if subs[k] else "none"
            if not subs[k]:
                raise R.NoEnglishAudioError("no english audio and no embedded english subtitles")
            _co(k)["subs"] = [[round(a, 3), round(b, 3), t] for a, b, t in subs[k]]; _co(k)["subs_origin"] = "embedded"
        if k not in subs:
            cs = (CACHE_IN.get(k) or {}).get("subs") or []
            emb = []
            if not str(srcs[k]).startswith("http"):
                emb = R.rank_sub_streams(infos[k][0]["streams"])
            # BiBi Dec 18: Endgame reused cached subtitles (VC:subs). Subtitles inside the file itself come first.
            if emb:
                subs[k] = R.get_subs(srcs[k], infos[k][0], plan, k)
                sub_origin[k] = R.SUB_ORIGIN.get(srcs[k], "embedded")
            elif cs:
                subs[k] = [(float(a), float(b), str(t)) for a, b, t in cs]; log("VC:subs")
                sub_origin[k] = (CACHE_IN.get(k) or {}).get("subs_origin") or "cache"
            elif plan.get("_short_clip") or float((infos[k][0].get("format") or {}).get("duration") or 0) < 900.0:
                _d0 = float((infos[k][0].get("format") or {}).get("duration") or 180.0)
                subs[k] = whisper_cues(srcs[k], _d0 / 2.0, _d0 / 2.0 + 5.0)
                sub_origin[k] = "whisper" if subs[k] else "none"
            else:
                subs[k] = R.get_subs(srcs[k], infos[k][0], plan, k)
                sub_origin[k] = R.SUB_ORIGIN.get(srcs[k], "none")
            if subs[k]:
                _co(k)["subs"] = [[round(a, 3), round(b, 3), t] for a, b, t in subs[k]]
                if sub_origin.get(k) not in (None, "cache"): _co(k)["subs_origin"] = sub_origin[k]
        return subs[k]
    sub_origin, real_subs_ = {}, {}
    def real_subs(k):
        """(cues, origin) of a REAL English subtitle for caption words (never speech-recognition text)."""
        if k not in real_subs_:
            L_ = subs_of(k); o_ = sub_origin.get(k)
            if o_ == "cache":     # saved before the origin was recorded: look again (embedded / download only)
                try:
                    L2_ = R.get_subs(srcs[k], infos[k][0], plan, k, allow_whisper=False)
                    o_ = R.SUB_ORIGIN.get(srcs[k], "none")
                    if L2_: L_ = L2_
                except Exception as e:
                    note(stage="real_subs", err=type(e).__name__); o_ = "none"
            real_subs_[k] = (L_, o_)
        return real_subs_[k]
    grade = grade_of(plan.get("grade"))   # punchy cinematic by default (BiBi Dec 17)
    QA["grade"] = plan.get("grade") or "punchy_cinematic"
    sharp = min(1.5, max(0.0, float(plan.get("sharpen", 0.6))))
    # ---- dialogue blocks
    clips = []
    for s in sorted(plan["scenes"], key=lambda s: s["order"]):
        k = key(s.get("episode")); Ls = subs_of(k)
        ap = R.ts(s["approx_time"]) if s.get("approx_time") else None
        _src_dur = float((infos[k][0].get("format") or {}).get("duration") or 0)
        if _src_dur > 0 and (plan.get("_short_clip") or _src_dur < 900.0) and (ap is None or ap > _src_dur):
            ap = _src_dur / 2.0
        bk = s["dialogue_start_text"][:80] + "|" + (s.get("dialogue_end_text") or "")[:80]
        hit_blk = None
        try:
            import vault_cache as VC
            bk = VC.block_key(s["dialogue_start_text"], s.get("dialogue_end_text"))
            cin_k = CACHE_IN.get(k) or {}
            fp_old = cin_k.get("src_fp")
            fp_stale = bool(fp_old and SRC_FP.get(srcs[k]) and fp_old != SRC_FP.get(srcs[k]))
            hit = None if fp_stale else (cin_k.get("blocks") or {}).get(bk)
            if hit:
                ap = float(hit[0]); hit_blk = hit; log("VC:blk")   # known exact spot from same source file
        except Exception: log("VC:w:blk")
        cap = float(s.get("max_clip_sec") or 30)
        m = None if _esub_src(srcs[k]) else cached_block(srcs[k], Ls, s, hit_blk, cap)
        if _esub_src(srcs[k]):
            m = esub_match_block(Ls, s["dialogue_start_text"], s.get("dialogue_end_text"), ap, s.get("pad") or [0.2, 0.35], cap)
            if not m.get("verified"):     # wording drift: the AI scene finder names the span in the same embedded cues
                m = ai_block(srcs[k], Ls, s, ap, cap, plan) or m
        elif m is not None:
            log("VC:blkok")
        else:
            m = ai_block(srcs[k], Ls, s, ap, cap, plan) or \
                match_block(srcs[k], Ls, s["dialogue_start_text"], s.get("dialogue_end_text"), ap, s.get("pad") or [0.2, 0.35], cap)
        q = {"order": s["order"], "expected": (s["dialogue_start_text"] + " ... " + (s.get("dialogue_end_text") or ""))[:200],
             "tried": m.get("tried")}
        # BiBi Dec 18 (Endgame + Weathering wrong-scene fix): the scene is found by the plan's exact lines (subtitle text,
        # approx_time only breaks ties), then the CUT clip's own audio (whisper on the vocals stem) must really say them.
        # Subtitle-only hits whose audio says something else (offset release / English dub vs subtitle script) are
        # re-searched in the audio around the subtitle time; still nothing -> the block FAILS. No random scene near approx_time.
        want_ = toks(s["dialogue_start_text"] + " " + (s.get("dialogue_end_text") or ""))
        def _cover(txt):
            got_ = toks(txt)
            if not want_ or not got_: return 0.0
            sm_ = difflib.SequenceMatcher(None, want_, got_, autojunk=False)
            return sum(b_.size for b_ in sm_.get_matching_blocks()) / len(want_)
        ok_ = bool(m.get("verified")) and m.get("method") in ("subtitle+vocals", "vocals_transcript", "forced_alignment", "esub_subtitle")
        if not ok_ and m.get("method") in ("subtitle_only", "subtitle_start_only") and m.get("st") is not None:
            hw_ = src_words(srcs[k], m["st"], m["en"] - m["st"])
            ht_ = " ".join(str(w[2]) for w in hw_)
            cv_ = _cover(ht_); q["whisper_cover"] = round(cv_, 2)
            if cv_ >= PLAN_COVER_MIN:
                m.update({"ws": list(hw_), "heard": ht_[:300], "verified": True, "unverified": False, "method": m["method"] + "+whisper"}); ok_ = True; log("M:wv")
            else:
                tm_ = subtitle_spot_check(srcs[k], Ls, s["dialogue_start_text"], s.get("dialogue_end_text"), s.get("pad") or [LEAD_PAD, HOLD_DEF], cap)
                if tm_: log("M:subspot")
                for ap_ in ([] if tm_ else [m.get("st")] + ([ap] if ap is not None else [])):
                    tm_ = transcript_match(srcs[k], s["dialogue_start_text"], s.get("dialogue_end_text"), float(ap_), s.get("pad") or [LEAD_PAD, HOLD_DEF], cap, radii=(120, 300, 480))
                    if tm_: break
                if tm_: m = tm_; ok_ = True; log("M:suboff:fix")
            # BiBi Dec 18: a subtitle text match alone used to be accepted here ("subtitle_exact")
            # even when the clip's own audio did not say the planned lines. Subtitle timing from a different
            # release then cut a different scene, and the captions showed over other shots.
            # Dialogue edits use English audio, so the cut must be confirmed by the audio. If the audio search
            # above did not find the planned lines, the block fails instead of cutting an unconfirmed scene.
        if not ok_ and not _esub_src(srcs[k]):     # Japanese audio: no English alignment (it would reject correct lines)
            # BiBi Dec 19: some planned lines were found in the subtitles,
            # but transcription did not confirm them, so the whole edit failed. Check those places again by
            # lining the planned words up with the clip's audio. Only a place where the audio supports the
            # planned words is used, and the caption times come from that same audio alignment.
            log("M:aligntry")
            txt_ = " ".join(m.get("caption") or []) or (s["dialogue_start_text"] + " " + (s.get("dialogue_end_text") or ""))
            if s["dialogue_start_text"].strip() == (s.get("dialogue_end_text") or "").strip():
                txt_ = " ".join(m.get("caption") or []) or s["dialogue_start_text"]
            centers_ = [m.get("st") if m.get("method") in ("subtitle_only", "subtitle_start_only") else None, ap]
            # subtitle-file offset measured from blocks of this same source whose audio already confirmed them
            offs_ = []
            for _ck, _cs, _cm, _cq in clips:
                if _ck != k: continue
                try:
                    cand_ = [c for c in sub_cands(Ls, _cs["dialogue_start_text"], None) if c[0] >= 85]
                    if not cand_ or not _cm.get("ws"): continue
                    sub_t_ = min((Ls[c[1]][0] for c in cand_), key=lambda t: abs(t - float(_cm["st"])))
                    aud_t_ = float(_cm.get("ws_st", _cm["st"])) + float(_cm["ws"][0][0])
                    if abs(aud_t_ - sub_t_) <= 600: offs_.append(aud_t_ - sub_t_)
                except Exception:
                    pass
            if offs_ and m.get("st") is not None and m.get("method") in ("subtitle_only", "subtitle_start_only"):
                centers_.append(float(m.get("cue_st", m["st"])) + statistics.median(offs_))
            _span_ = (float(m["en"]) - float(m["st"])) if (m.get("st") is not None and m.get("en") is not None) else 0.0
            win_ = min(29.0, max(8.0, cap + 6.0, _span_ + 6.0))
            af_ = alignment_find(srcs[k], txt_, centers_, win_, s.get("pad") or [LEAD_PAD, HOLD_DEF], cap)
            if af_:
                # BiBi Dec 21: forced alignment can stretch the planned words over ANY speech. The speech at the
                # found place must also be heard saying a good part of the planned words, else it is a random scene.
                try:
                    hw_ = src_words(srcs[k], float(af_["st"]), float(af_["en"]) - float(af_["st"]))
                    cv_ = _cover(" ".join(str(w[2]) for w in hw_))
                except Exception:
                    cv_ = 0.0
                q["align_cover"] = round(cv_, 2)
                if cv_ >= ALIGN_COVER_MIN:
                    m = af_; ok_ = True; log("M:align")
                else:
                    log("M:align:x")
        if not ok_ and not _esub_src(srcs[k]):
            p_centers_ = [m.get("st") if m.get("method") in ("subtitle_only", "subtitle_start_only") else None, ap]
            p_centers_ += sub_paraphrase_centers(Ls, s["dialogue_start_text"], ap)
            pm_ = paraphrase_match(srcs[k], s["dialogue_start_text"], s.get("dialogue_end_text"),
                                   p_centers_, s.get("pad") or [LEAD_PAD, HOLD_DEF], cap)
            if pm_ is not None:
                m = pm_; ok_ = True; log("M:para")
        if not ok_:
            # BiBi Dec 21 rescue: never drop the edit because the plan file quoted a wrong line / wrong scene
            used_cues_ = [tuple(c_[2]["ai"]["cues"]) for c_ in clips if c_[0] == k and c_[2].get("ai")]
            m_r = ai_rescue(srcs[k], Ls, s, cap, plan, used_cues_ if Ls else [], ap=ap)
            if m_r is not None:
                m = m_r; ok_ = True; q["rescue"] = True
        if not ok_:
            q.update({"status": "FAILED", "why": "planned_lines_not_found", "method_seen": m.get("method"),
                      "fail_note": "planned dialogue not found in subtitles/audio with high confidence -> edit not made (no random scene)",
                      "closest_start": m.get("closest_start")})
            # the plan names this scene's time: cut the planned scene there instead of dropping the edit
            pt_ = R.ts(s["approx_time"]) if s.get("approx_time") else None
            m_pt = plan_time_block(srcs[k], Ls, pt_, s.get("pad") or [LEAD_PAD, HOLD_DEF], cap,
                                   esub=_esub_src(srcs[k])) if pt_ is not None else None
            if m_pt is not None:
                m = m_pt; ok_ = True; q["plan_time_cut"] = True
            else:
                QA["blocks"].append(q); log("M:x:nf"); continue
        q.update({"status": "unverified" if m.get("unverified") else "verified", "method": m.get("method"), "matched": m["matched"],
                  "heard": m["heard"], "src_t": round(m["st"], 2), "dur": round(m["en"] - m["st"], 2)})
        if m.get("closest_start") is not None: q.update({"closest_start": m["closest_start"], "closest_end": m["closest_end"]})
        if m.get("ai"): q["ai"] = m["ai"]
        QA["blocks"].append(q)
        if m.get("st") is not None and not m.get("unverified"):
            _co(k)["blocks"][bk] = [round(float(m["st"]), 2), round(float(m["en"]), 2)]
            _co(k).setdefault("clips", {})[bk] = {"st": round(float(m["st"]), 2), "en": round(float(m["en"]), 2),
                                                  "start": s["dialogue_start_text"][:200], "end": (s.get("dialogue_end_text") or "")[:200],
                                                  "method": str(m.get("method"))}
        # BiBi Dec 18: remember the clip start that the matched words in m["ws"] are measured from,
        # because later trims can move m["st"].
        m.setdefault("ws_st", float(m["st"]))
        if m.get("ai") and (m["ai"].get("rescue") or m["ai"].get("start_text")):
            # the real spoken cue lines (not the plan's possibly wrong quote) drive the lead / tail trims below
            s = dict(s, dialogue_start_text=m["ai"]["start_text"], dialogue_end_text=m["ai"]["end_text"])
        elif m.get("paraphrase_start"):
            s = dict(s, dialogue_start_text=m["paraphrase_start"],
                     dialogue_end_text=m.get("paraphrase_end") or m["paraphrase_start"])
        clips.append((k, s, m, q))
    log(f"M:{len(clips)}:{sum(1 for c in clips if c[2].get('unverified'))}")
    n_req = len(plan["scenes"]); QA["preflight"] = {"requested": n_req, "resolved": len(clips),
        "methods": [c[2].get("method") for c in clips]}
    log(f"PF:{len(clips)}/{n_req}")          # pre-flight: every requested dialogue block resolved (coded, no titles)
    if len(clips) < n_req:
        QA["fail_note"] = "planned dialogue line(s) not found with high confidence: " + ", ".join(str(b.get("order")) for b in QA["blocks"] if b.get("status") == "FAILED")
        log("PF:x"); raise RuntimeError("planned dialogue not found")
    for _k, s, m, _q in clips:      # no dead footage: start ~0.7 s before the FIRST PLANNED word, end 1-2 s after the LAST one
        if m.get("method") in ("forced_alignment", "esub_subtitle", "plan_time"):
            continue    # BiBi Dec 19: these clip edges already come from the audio alignment of the planned words
        try:
            d0 = float(m["en"]) - float(m["st"])
            wsc = src_words(srcs[_k], float(m["st"]), d0)       # the cut clip's own audio (vocals stem)
            rs_, i0_, _ = find_seq(toks(s["dialogue_start_text"]), wsc)
            re_, _, j1_ = find_seq(toks(s.get("dialogue_end_text") or s["dialogue_start_text"]), wsc, last=True, lo=i0_ or 0) if i0_ is not None else (0, None, None)
            _q["anchor"] = {"start": round(rs_, 2), "end": round(re_, 2)}
            a_ = wsc[i0_][0] if (i0_ is not None and rs_ >= 0.5) else (wsc[0][0] if wsc else None)
            e_ = wsc[j1_][1] if (j1_ is not None and re_ >= 0.5) else (max(w[1] for w in wsc) if wsc else None)
            if a_ is not None and a_ > LEAD_MAX:
                cut_ = a_ - LEAD_PAD
                m["st"] = float(m["st"]) + cut_; d0 -= cut_; e_ = None if e_ is None else e_ - cut_
                _q["lead_trim"] = round(cut_, 2); log("H:lead")
            if e_ is not None:
                hold = min(HOLD_MAX, max(0.3, float(s.get("post_hold_sec") if s.get("post_hold_sec") is not None else HOLD_DEF)))
                if d0 > e_ + hold + 0.05:
                    m["en"] = float(m["st"]) + e_ + hold; _q["tail_trim"] = round(d0 - (e_ + hold), 2); log("H:trim")
        except Exception as e: note(stage="holdtrim", err=type(e).__name__)
    # BiBi Dec 21: one Gemini look at every finished dialogue cut (picture + timed captions): small edge fixes,
    # a confident "wrong scene / credits" gets one rescue try, any failure keeps the clip as it is.
    for n_c, (k_c, s_c, m_c, q_c) in enumerate(list(clips)):
        try:
            cq_ = gemini_cut_qa(srcs[k_c], m_c, s_c, plan)
            if not cq_: continue
            if m_c.get("method") == "plan_time":
                cq_.pop("flagged", None)    # cut at the plan's own time on purpose: never swapped for another scene
            q_c["gemini_cut"] = cq_
            if cq_.get("flagged"):
                used_ = [tuple(c_[2]["ai"]["cues"]) for c_ in clips if c_[0] == k_c and c_[2].get("ai") and c_[2] is not m_c]
                if m_c.get("ai"): used_.append(tuple(m_c["ai"]["cues"]))
                m_new = ai_rescue(srcs[k_c], subs_of(k_c), s_c, float(s_c.get("max_clip_sec") or 30), plan, used_,
                                  ap=R.ts(s_c["approx_time"]) if s_c.get("approx_time") else None)
                if m_new is not None:
                    m_new.setdefault("ws_st", float(m_new["st"]))
                    s_n = dict(s_c, dialogue_start_text=m_new["ai"]["start_text"], dialogue_end_text=m_new["ai"]["end_text"])
                    clips[n_c] = (k_c, s_n, m_new, q_c); q_c["gemini_cut"]["replaced"] = True; log("CQ:swap")
        except Exception as e:
            log(f"CQ:w:{type(e).__name__}")
    clips = [(k, s, m) for k, s, m, _q in clips]
    sc_chk = check_and_fix_scene_cuts(clips, srcs, infos)
    ov_fixes = 0
    # BiBi Dec 18: two dialogue blocks must not play the same part of the source twice.
    # If a later block overlaps an earlier one, cut the overlap off so the same lines are not heard again.
    for j in range(1, len(clips)):
        kj, sj, mj = clips[j]
        for ki, si, mi in clips[:j]:
            if ki != kj: continue
            if mj["st"] < mi["en"] and mj["en"] > mi["st"]:
                if mj["st"] >= mi["st"] and mj["en"] > mi["en"]:
                    mj["st"] = mi["en"]; ov_fixes += 1; log("D:ovcut")
                elif mj["en"] <= mi["en"] and mj["st"] < mi["st"]:
                    mj["en"] = mi["st"]; ov_fixes += 1; log("D:ovcut")
                elif mi["st"] <= mj["st"] and mj["en"] <= mi["en"]:
                    mj["dup"] = True; ov_fixes += 1; log("D:ovdup")
    clips = [c for c in clips if not c[2].get("dup") and c[2]["en"] - c[2]["st"] >= 0.5]
    sc_chk["overlap_fixes"] = ov_fixes
    if not lang_free and clips:
        # BiBi Dec 18: voice loudness is checked HERE, at the clip step, before montage cutting / mixing / 4K encode.
        vox_rows = []
        qb_v = {b["order"]: b for b in QA["blocks"]}
        for k_v, s_v, m_v in clips:
            vdb_, fix_ = check_block_voice(k_v, srcs[k_v], float(m_v["st"]), float(m_v["en"]) - float(m_v["st"]), qb_v.get(s_v["order"]))
            vox_rows.append({"block": s_v["order"], "vox_rms_db": vdb_, "fix": fix_})
        QA["vox_blocks"] = vox_rows
        QA["audio"]["vox_blocks"] = vox_rows
        QA["audio"]["vox_dialogue_rms_db"] = round(float(statistics.median([r_["vox_rms_db"] for r_ in vox_rows])), 1)
        QA["checks"]["voice"] = {"ok": True, "blocks": len(vox_rows), "fixed": sum(1 for r_ in vox_rows if r_["fix"])}
    sc_chk["ok"] = bool(clips or music_only)
    QA["checks"]["scene_cut"] = sc_chk
    qb = {b["order"]: b for b in QA["blocks"]}
    log(f"M:{len(clips)}")
    if not clips and not music_only: raise RuntimeError("no block verified")
    th = plan.get("top_hook"); hook_png = None; hh = 0
    if th and th.get("text"):
        import top_hook
        hook_png, _hx, _hy, hh = top_hook.make_box(th["text"], th.get("style") or "white_box_above_video", 0, 0, CW, os.path.join(WORK, "tophook.png"), gap=0, y_abs=0)
    # Measure true uncropped source aspect (Skywalker geometry: never crop or stretch the picture)
    if clips:
        k0, _s0, m0 = clips[0]; t00, d00 = m0["st"], min(4.0, max(0.5, m0["en"] - m0["st"]))
    else:   # music_only: geometry from the first montage shot
        mm0 = next((mm for mm in ((plan.get("flashback") or {}).get("moments") or []) if R.ts(mm.get("timestamp_or_dialogue") or "") is not None), None)
        if mm0 is None: raise RuntimeError("music_only needs montage shots")
        k0 = key(mm0.get("episode")); t00, d00 = R.ts(mm0["timestamp_or_dialogue"]), 4.0
    _info0, sw0, sh0 = infos[k0]
    cw0, ch0, _cx0, _cy0 = content_rect(srcs[k0], t00, d00, sw0, sh0)
    src_aspect = cw0 / max(1.0, float(ch0))
    L = layout_for(mode, src_aspect, bar=hh); bw, bh, bx, by = L["bw"], L["bh"], L["bx"], L["by"]
    QA["layout"].update({"box": [bx, by, bw, bh]})
    # ---- timeline plan: Gemini decides order/number of dialogue clips and whether there is a montage
    MAX_TOTAL = 90.0
    fb = plan.get("flashback") or {}
    has_mon = bool(fb) and fb.get("present", True) and fb.get("duration_sec") is not None
    mx_, df_ = (MON_MAX_MUSIC_ONLY, MON_DEF_MUSIC_ONLY) if music_only else (MON_MAX, MON_DEF)
    Mdur = min(mx_, float(fb.get("duration_sec") or df_)) if has_mon else 0.0
    if has_mon and fb.get("duration_sec") and float(fb["duration_sec"]) > mx_: log("MN:cap")
    items = [(c[1].get("block_order", c[1]["order"]), "d", i) for i, c in enumerate(clips)]
    if has_mon: items.append((fb.get("block_order") or 10 ** 6, "m", None))
    items.sort(key=lambda x: (x[0], x[1]))
    plan_items = []; t_ = 0.0
    for ordv, kind, idx in items:
        if kind == "d":
            dur = clips[idx][2]["en"] - clips[idx][2]["st"]
            if t_ + dur > MAX_TOTAL: QA.setdefault("dropped_over_cap", []).append(ordv); continue
        else:
            dur = min(Mdur, MAX_TOTAL - t_)
            if dur < 1.0: continue
        plan_items.append((kind, ordv, t_, dur, idx)); t_ += dur
    total = t_
    tempo, beats, song_len = R.beats_of(song)
    song_p = plan.get("song") or {}
    drop = float(song_p.get("beat_drop_sec") if song_p.get("beat_drop_sec") is not None else (cat_entry.get("beat_drop_sec") or 0))
    drop_o = (plan.get("audio") or {}).get("drop_order")
    ref = next((it for it in plan_items if drop_o is not None and it[1] == drop_o), None) or next((it for it in plan_items if it[0] == "m"), None)
    s0 = float(song_p.get("start_sec") or 0)
    offset = s0   # song_bed always plays straight from s0 -> timeline second t hears song second s0 + t
    note(stage="music", drop=drop, offset=round(offset, 2), tempo=round(tempo, 1), drop_at=None if ref is None else round(ref[2], 2))
    all_beats = [b - s0 for b in beats]
    mon_it = next((it for it in plan_items if it[0] == "m"), None)
    mon_start = mon_it[2] if mon_it else total; mon_end = mon_it[2] + mon_it[3] if mon_it else total
    tl_beats = [b for b in all_beats if mon_start - 0.01 <= b <= mon_end]
    grid = []
    if mon_it:
        grid = tl_beats[::1 if tempo < 100 else 2] if len(tl_beats) > 2 else [mon_start + i for i in range(int(mon_it[3]) + 1)]
        if not grid or grid[0] > mon_start + 0.3: grid = [mon_start] + grid
        grid = [g for g in grid if g < mon_end - 0.35] + [mon_end]
        g2 = []
        for g0, g1 in zip(grid, grid[1:]):          # shots ~0.4-1 s: split long beat gaps
            n_ = max(1, int(round((g1 - g0) / 0.75))); g2 += [g0 + (g1 - g0) * q / n_ for q in range(n_)]
        grid = g2 + [grid[-1]]
    # ---- render dialogue boxes + captions + audio stems
    segs, words, shots_tl, faces_tl, dlg_windows, flashes = [], [], [], [], [], []
    dlg = np.zeros((int(total * SR) + SR, 2), np.float32)
    tpos = 0.0
    mon_t1 = None
    mon_t0 = None   # where the montage starts: song stays low (dialogue level) from 0s until here
    def put_audio(src, st, dur, at):
        a = np.array(vocals48(src, st, dur), np.float32)   # BiBi Dec 18: voices only, movie's own score removed
        fr = a[: len(a) // 480 * 480].reshape(-1, 480, 2); e = np.sqrt((fr ** 2).mean(axis=(1, 2)))
        act = e[e > 10 ** (-45 / 20)]
        if len(act):
            g = 10 ** (-18 / 20) / float(np.sqrt((act ** 2).mean()))     # speech active RMS -> -18 dBFS (~-14 LUFS speech)
            a *= min(g, 0.98 / max(1e-6, float(np.abs(a).max())))
        i = int(at * SR); n = min(len(a), len(dlg) - i)
        if n > 0: dlg[i:i + n] += a[:n]
    def add_shots(info, t0, sw, sh):
        for sh_ in info:
            shots_tl.append((t0 + sh_["t0"], t0 + sh_["t1"]))
            x, sc, ox, oy = sh_["map"]
            for t, ff in sh_["samples"]:
                faces_tl.append((t0 + t, [((bx + ox + (f[0] - x) * sc) / 2, (by + oy + f[1] * sc) / 2, f[2] * sc / 2, f[3] * sc / 2) for f in ff]))
    used_iv = [(clips[i][0], clips[i][2]["st"] - 1.0, clips[i][2]["en"] + 1.0) for _, _, _, _, i in plan_items if i is not None]
    _lens = {}
    def _src_len(src):
        if src not in _lens:
            try: _lens[src] = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", src], text=True, timeout=20).strip())
            except Exception: _lens[src] = 3600.0
        return _lens[src]
    ckind = str(plan.get("kind") or plan.get("content_type") or "movie")
    def _safe(k):
        """allowed montage range: movies never in the last min(300 s, 8%); episodes/anime skip OP head + ED tail (last 12%)"""
        try: dur_k = float(infos[k][0].get("format", {}).get("duration") or 0) or _src_len(srcs[k])
        except Exception: dur_k = _src_len(srcs[k])
        # BiBi Dec 18: movies can have a post-credit scene after the end credits, so leave out the final part.
        if ckind == "movie" and dur_k > 1800: return 90.0, min(dur_k - 420.0, dur_k * 0.88)
        if dur_k > 900:
            # BiBi Dec 18: skip the intro at the start and the credits / post-credit scene at the end.
            if ckind in ("anime", "series", "cartoon"): return min(120.0, dur_k * 0.08), dur_k * 0.84
            return min(150.0, dur_k * 0.1), dur_k * 0.84
        return 0.0, dur_k * 0.88
    def _clamp(k, t, d):
        lo, hi = _safe(k)
        if lo <= t <= hi - d: return t
        span = max(1.0, hi - lo - d)
        return lo + ((t - lo) % span)
    MIN_GAP = 8.0   # BiBi Dec 17 (Gladiator fix): montage shots must be >= 8 s apart from every used clip -> no repeats
    def _free(k, t, d, gap=MIN_GAP):
        return all(not (kk == k and t < b + gap and t + d > a - gap) for kk, a, b in used_iv)
    moments, holds, specs = [], [], []
    for mm in (fb.get("moments") or []):
        if mm.get("dialogue"): continue
        t = R.ts(mm["timestamp_or_dialogue"])
        if t is not None:
            moments.append((key(mm.get("episode")), t)); holds.append(float(mm.get("hold_sec") or 0))
            specs.append({"slow_mo": mm.get("slow_mo"), "zoom": mm.get("zoom") or "none", "transition": mm.get("transition") or "cut",
                          "fx": mm.get("fx") or "none"})
    # music_only with a hold_sec on EVERY planned shot: the plan's own shot order + lengths drive the cuts exactly
    explicit = bool(music_only and moments and len(holds) == len(moments) and all(h > 0 for h in holds))
    drop_grade = plan.get("drop_grade") if music_only else None
    if drop_grade and drop_grade not in GRADES: drop_grade = None
    if plan.get("drop_grade_at_sec") is not None: drop_at = float(plan["drop_grade_at_sec"])
    else: drop_at = (drop - offset) if music_only else None
    shot_meta = []   # per rendered montage shot: transition in, output start/length
    if not moments: moments = [(c[0], c[2]["st"]) for c in clips]
    planned_moments = list(moments)      # the plan's own montage shots (before any vision change)
    lock_win = None
    try:     # BiBi Dec 21: one Gemini vision look at all candidate shots (no credits / text / black / extreme close-ups)
        _ref = None      # main speaking character: middle of the edit's first dialogue clip (none on scene-only edits)
        if clips and not music_only:
            _ref = (clips[0][0], (clips[0][2]["st"] + clips[0][2]["en"]) / 2.0)
        moments = vision_vet_moments(plan, srcs, moments, (len(grid) - 1) if mon_it and len(grid) > 1 else len(moments),
                                     _safe, _free, explicit, ref=_ref)
    except Exception as e:
        log(f"VV:x:{type(e).__name__}")
    vision_rejected_ts = [float(r["sec"]) for r in (QA.get("vision_rejected") or []) if r.get("sec") is not None]
    if mon_it and not music_only and not explicit and not plan.get("exact_cuts"):
        try:     # BiBi Dec 21: montage of one planned scene stays locked to that scene
            _dl = [(kk, a + 1.0, b - 1.0) for kk, a, b in used_iv]
            lock_win = montage_lock_window(planned_moments, _dl)
            if lock_win:
                moments = montage_relock(planned_moments, moments, lock_win)
                if vision_rejected_ts:
                    _kept_m = [(kk, tt) for kk, tt in moments if all(abs(float(tt) - rx) >= 1.0 for rx in vision_rejected_ts)]
                    if _kept_m:
                        moments = _kept_m
                QA["montage_lock"] = {"window": [round(lock_win[1], 1), round(lock_win[2], 1)],
                                      "wide": [round(lock_win[3], 1), round(lock_win[4], 1)], "planned": len(planned_moments)}
                log("MN:lock")
        except Exception as e:
            lock_win = None; log(f"MN:lockx:{type(e).__name__}")
    dialogue_beats, montage_beats = [], []
    for kind, ordv, t0_, dur_, idx in plan_items:
        if kind == "d":
            i = idx; k, s, m = clips[i]
            if m["en"] - m["st"] > dur_ + 0.01: m["en"] = m["st"] + dur_
            d = m["en"] - m["st"]
            # captions strictly from whisper word times of the actual cut clip audio (vocals stem) -> no dub/subtitle offset
            _es = _esub_src(srcs[k])     # BiBi Dec 21: Japanese audio + English soft subtitles -> captions from the cues
            ws_clip = [] if _es else src_words(srcs[k], m["st"], d)
            tsrc = "vocals"
            caps, n_interp = [], 0
            meth_ = str(m.get("method"))
            # BiBi Dec 18: cue times were measured from the clip start at match time. The lead trim can move
            # that start later, so shift the cues by the same amount to keep them on the spoken words.
            cue_shift = float(m.get("cue_st", m["st"])) - float(m["st"])
            cue_caps = [(a + cue_shift, b + cue_shift, w) for a, b, w in (m.get("cues") or []) if -0.05 <= a + cue_shift < d - 0.05]
            cue_caps = [(max(0.0, a), min(d, b), w) for a, b, w in cue_caps]
            # BiBi Dec 18: every dialogue clip keeps the subtitle wording, but each caption word is
            # timed by the words actually heard in this cut clip's audio. Subtitle cue times were used before
            # for subtitle matches, and when those times came from a different release the captions showed on
            # the wrong scene while the speaking scene had none.
            cap_txt = list(m.get("caption") or [])
            cue_words = list(cue_caps)
            if not cap_txt and cue_words:
                cap_txt = [w for _, _, w in cue_words]
            if cap_txt and ws_clip:
                caps, n_interp = align_heard(cap_txt, ws_clip, d, cues=cue_words if len(cue_words) == len(cap_txt) else None)
                tsrc = "vocals"
            if not caps and ws_clip:
                # the subtitle words could not be tied to the audio: caption the words actually heard in this clip,
                # at the time they are heard, so the speaking moment still has its subtitle
                caps = [(a, b, getattr(w, "raw", "") or str(w)) for a, b, w in ws_clip if -0.05 <= a < d - 0.05]
                n_interp = 0; tsrc = "whisper_words"; log("CAP:heard")
            # BiBi Dec 18: never place captions at the subtitle file's own cue times. If the first
            # speech-recognition pass heard no words, listen again without the voice-activity filter,
            # and then on the raw audio track. Only words actually heard in this clip can time captions.
            if not ws_clip and not _es:
                try:
                    retry_ = src_words(srcs[k], m["st"], d, vad=False)
                except Exception as e:
                    retry_ = []; note(stage="cap_retry", err=type(e).__name__)
                if not retry_:
                    try:
                        retry_ = words_of(pcm(srcs[k], m["st"], d), "small.en", False)
                    except Exception as e:
                        retry_ = []; note(stage="cap_retry_raw", err=type(e).__name__)
                if retry_ and cap_txt:
                    _want = [norm(w).replace(" ", "") for w in cap_txt if norm(w)]
                    _got = [str(w[2]) for w in retry_]
                    _sm = difflib.SequenceMatcher(None, _want, _got, autojunk=False)
                    _hit = sum(b_.size for b_ in _sm.get_matching_blocks()) / max(1, len(_want))
                    if _hit < 0.5:
                        retry_ = []     # words heard on the retry do not match this dialogue: do not caption them
                if retry_:
                    ws_clip = retry_
                    log("CAP:retry")
                    if cap_txt:
                        caps, n_interp = align_heard(cap_txt, ws_clip, d, cues=None)
                        tsrc = "vocals"
                    if not caps:
                        caps = [(a, b, getattr(w, "raw", "") or str(w)) for a, b, w in ws_clip if -0.05 <= a < d - 0.05]
                        n_interp = 0; tsrc = "whisper_words"; log("CAP:heard")
            if not caps and not _es:
                # BiBi Dec 18: the caption pass heard nothing, so use the words that speech recognition heard
                # in this same clip while the dialogue was being matched. Those times come from the clip's audio,
                # never from the subtitle file's cue times.
                _wsh = float(m.get("ws_st", m.get("cue_st", m["st"]))) - float(m["st"])
                mw_ = []
                for a_, b_, w_ in (m.get("ws") or []):
                    a2_, b2_ = float(a_) + _wsh, float(b_) + _wsh
                    if -0.05 <= a2_ < d - 0.05:
                        mw_.append((max(0.0, a2_), min(d, max(b2_, a2_ + 0.05)), w_))
                if mw_ and cap_txt:
                    _want = [norm(w).replace(" ", "") for w in cap_txt if norm(w)]
                    _got = [str(w[2]) for w in mw_]
                    _sm = difflib.SequenceMatcher(None, _want, _got, autojunk=False)
                    _hit = sum(b_.size for b_ in _sm.get_matching_blocks()) / max(1, len(_want))
                    if _hit >= 0.5:
                        caps, n_interp = align_heard(cap_txt, mw_, d, cues=None)
                if not caps and mw_:
                    caps = [(a_, b_, getattr(w_, "raw", "") or str(w_)) for a_, b_, w_ in mw_]
                    n_interp = 0
                if caps:
                    ws_clip = mw_
                    tsrc = "matched_audio"
                    log("CAP:matched")
            if meth_ == "forced_alignment" and m.get("ws"):
                # BiBi Dec 19: this clip was confirmed by lining the planned words up with its own audio,
                # so caption those planned words at the times that alignment found in this audio.
                _wsh = float(m.get("ws_st", m["st"])) - float(m["st"])
                al_caps = []
                for a_, b_, w_ in m["ws"]:
                    a2_, b2_ = float(a_) + _wsh, float(b_) + _wsh
                    if -0.05 <= a2_ < d - 0.05:
                        al_caps.append((max(0.0, a2_), min(d, max(b2_, a2_ + 0.08)), getattr(w_, "raw", "") or str(w_)))
                if al_caps:
                    caps = al_caps; n_interp = 0; tsrc = "forced_alignment"
                    ws_clip = [(a_, b_, w_) for a_, b_, w_ in al_caps]
                    log("CAP:align")
            if _es:
                caps = esub_caps(real_subs(k)[0], m["st"], d); n_interp = 0; tsrc = "esub_cues"
                if caps: log("CAP:esub")
            if meth_ != "forced_alignment" and cap_txt and d <= 90.0 and not _es:
                # BiBi Dec 19: for every dialogue clip, line the caption words up with this clip's own audio.
                # BiBi Dec 19 (sync fix): only a clearly supported alignment (0.7 frac / 0.5 median, see
                # ALIGN_FRAC_OVERRIDE) may replace the caption times found above from words heard in the
                # clip; a weak one is ignored. Clips longer than the 29 s single-pass limit are aligned
                # in chunks inside forced_align, so the d <= 29 cap is gone.
                try:
                    _atxt = " ".join(str(w) for w in cap_txt)
                    _abest = None
                    for _kind in ("vox", "raw"):
                        _arr = vocals(srcs[k], m["st"], d) if _kind == "vox" else pcm(srcs[k], m["st"], d)
                        _aw = forced_align(_arr, _atxt)
                        _af, _am = align_confidence(_aw)
                        if _af >= ALIGN_FRAC_OVERRIDE and _am >= ALIGN_MED_OVERRIDE and (_abest is None or _af + _am > _abest[0]):
                            _abest = (_af + _am, _aw)
                        if _kind == "vox" and _af >= ALIGN_FRAC_OVERRIDE and _am >= ALIGN_MED_OVERRIDE: break
                    if _abest is not None:
                        _afx = _fix_align_times(_abest[1])
                        _ac = [(max(0.0, a_), min(d, max(b_, a_ + 0.08)), getattr(w_, "raw", "") or str(w_))
                               for a_, b_, w_, _p in _afx if -0.05 <= a_ < d - 0.05]
                        if _ac:
                            caps = _ac; n_interp = 0; tsrc = "forced_alignment"
                            ws_clip = [(a_, b_, w_) for a_, b_, w_ in _ac]
                            meth_ = "forced_alignment"
                            log("CAP:align")
                except Exception as e:
                    note(stage="cap_align", err=type(e).__name__)
            if not caps:
                # no word was heard in this clip by any audio pass: show no caption here rather than a subtitle-file time
                log("CAP:noheard")
                QA.setdefault("caption_missing", []).append(s["order"])
            caps = speech_only(caps, ws_clip)
            if not _es:
                try: caps = snap_onsets(caps, vocals(srcs[k], m["st"], d))
                except Exception as e: note(stage="snap", err=type(e).__name__)
            # BiBi Dec 19/20 (sync fix): every clip's caption times go through the second transcription pass as a
            # cross-check. resync only moves a word that is clearly misplaced (more than RESYNC_MAX_DEV from the
            # bias-free heard time); realign_if_drift only shifts a whole clip that is off by BLOCK_DRIFT_MIN+.
            if not _es: caps = resync(srcs[k], m["st"], d, caps)
            # subtitle words replace the heard words BEFORE the sync check, so QA measures the captions that render
            _Lr, _or = real_subs(k)
            _sc = None if _es else srt_caps_for_cut(_Lr, m["st"], d, caps if caps else ws_clip, s["order"], _or)
            if _sc:
                caps = _sc; qb[s["order"]]["caption_text"] = "subtitle"
            caps = dedupe_consecutive_caps(caps)
            caps = mono(caps, d)
            caps = drop_dangling_tail(caps, d)
            qb[s["order"]]["caption_timing"] = tsrc
            if _es:      # English whisper cannot measure drift on Japanese speech: the cues are this file's own times
                med, nm, sync_fixed, ref_bias = None, len(caps), False, None
            else:
                caps, med, nm, sync_fixed, ref_bias = realign_if_drift(srcs[k], m["st"], d, caps)
                caps = spoken_caption_words(srcs[k], m["st"], d, caps, s["order"])
            QA["sync"].append({"block": s["order"], "median_ms": med, "n": nm, "interp": n_interp, "words": len(caps), "timing": tsrc,
                               "fixed": sync_fixed, "ref_bias_ms": ref_bias})
            # tighten dead gaps (> GAP_MAX s) between two lines: the clip is cut into speech runs played back to back
            runs_, cur_ = [], None
            for a, b, _w in sorted(caps):
                if cur_ and a - cur_[1] > GAP_MAX: runs_.append(cur_); cur_ = None
                cur_ = [a, b] if cur_ is None else [cur_[0], max(cur_[1], b)]
            if cur_: runs_.append(cur_)
            if len(runs_) > 1:
                iv_ = [(0.0 if n_ == 0 else max(0.0, r_[0] - LEAD_PAD), d if n_ == len(runs_) - 1 else min(d, r_[1] + 0.9)) for n_, r_ in enumerate(runs_)]
                qb[s["order"]]["gap_tightened"] = round(d - sum(y - x for x, y in iv_), 2); log("H:gap")
            else:
                iv_ = [(0.0, d)]
            for n_, (x0, x1) in enumerate(iv_):
                if x1 - x0 < 0.3: continue
                p = os.path.join(WORK, f"d{i}_{n_}.mp4")
                info = box_segment(srcs[k], m["st"] + x0, x1 - x0, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"d{i}_{n_}", push=s.get("push_in") is True)
                segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
                QA["faces"].setdefault(f"block{s['order']}", []).extend({"kind": x["kind"], "w": x["w"], "faces": x["faces"], "cut": x["cut_faces"]} for x in info)
                d_real = real_dur(p, x1 - x0)
                dialogue_beats.append({"path": p, "t0": tpos, "t1": tpos + d_real, "dur": d_real,
                                       "k": k, "src_t": float(m["st"]) + float(x0), "seg_idx": len(segs) - 1,
                                       "text": s.get("dialogue_start_text") or "", "end_text": s.get("dialogue_end_text") or "",
                                       "grade": grade, "push": s.get("push_in") is True, "x0": float(x0),
                                       "piece_off": float(x0) if n_ > 0 else 0.0, "clip_caps": list(caps),
                                       "beat_caps": " ".join(str(w) for a, b, w in caps if x0 <= a < x1)})
                words += [{"t0": tpos + a - x0, "t1": tpos + min(b, x1) - x0, "word": w.upper(), "phrase": bool(_es)} for a, b, w in caps if x0 <= a < x1]
                put_audio(srcs[k], m["st"] + x0, x1 - x0, tpos)
                for a_, b_ in speech_spans([(a - x0, min(b, x1) - x0, w) for a, b, w in caps if x0 <= a < x1], d_real): dlg_windows.append((tpos + a_, tpos + b_, 1.0))
                tpos += d_real
        else:
            def _credit_text(arr, tc):
                """OP/ED staff text drawn over animation: thin, high-contrast text rows that stay STILL while the picture moves.
                anime/series only; stricter inside the usual OP window (2-7 min) and the ED tail."""
                # BiBi Dec 18: movies and web series can also show intro or credit text, so check every type.
                try:
                    lo_s, hi_s = _safe_cur
                    in_op = 100.0 <= tc <= 450.0 or tc >= hi_s - 30.0
                    a0, a1 = arr[0], arr[-1]
                    gx0 = np.abs(np.diff(a0, axis=1)) > 55; gx1 = np.abs(np.diff(a1, axis=1)) > 55
                    still = gx0 & gx1 & (np.abs(a0[:, 1:] - a1[:, 1:]) < 6)       # same sharp edges in first + last frame
                    rows = still.mean(axis=1) > (0.05 if in_op else 0.09)
                    runs, n_ = 0, 0
                    for r_ in list(rows) + [False]:
                        if r_: n_ += 1
                        else:
                            if 2 <= n_ <= 9: runs += 1
                            n_ = 0
                    moving = float(np.abs(a0 - a1).mean()) > 6.0
                    hit = runs >= (1 if in_op else 2) and moving
                    if hit: log("MN:credtxt")
                    return hit
                except Exception:
                    return False
            def _best_action_ts(src_p, t_hint, d_clip, only_hint=False):
                """+-20 s around the plan's time: the most kinetic piece that sits INSIDE one shot (no cut mid-clip).
                only_hint=True checks just the plan's own time (black / credits check) and does not move it."""
                def probe_(tc):
                    n_ = 8; dd = d_clip + 0.25
                    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{tc:.2f}", "-i", src_p, "-t", f"{dd:.2f}",
                                          "-vf", f"fps={n_},scale=160:90,format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=20).stdout
                    nf = len(raw) // (160 * 90)
                    if nf < 2: return None
                    arr = np.frombuffer(raw[:nf * 160 * 90], np.uint8).reshape(nf, 90, 160).astype(np.float32)
                    if float(arr.mean()) < 22.0: return None
                    mid = arr[len(arr) // 2]
                    blk = float((mid < 25).mean()); bright = (mid > 190).mean(axis=1)
                    if float(mid.mean()) < 18.0 or float(mid.std()) < 6.0: return None          # black / flat
                    if blk > 0.75 and 0 < int((bright > 0.02).sum()) < 40: return None         # white text rows on black = credits
                    if _credit_text(arr, tc): return None                                       # OP/ED credits text over picture
                    if shot_credit_card(src_p, tc, d_clip): return None                         # credit drawings / title cards
                    df = np.abs(np.diff(arr, axis=0)).mean(axis=(1, 2))
                    cut = [i for i, v in enumerate(df) if v > max(28.0, 3.5 * float(np.median(df)))]
                    calm = [v for i, v in enumerate(df) if i not in cut]
                    return (float(np.mean(calm)) if calm else 0.0, [(i + 1) / n_ for i in cut])
                try:
                    best_t, best_sc = max(0.0, t_hint), -1.0
                    lo_, hi_ = _safe_cur
                    for off in ((0.0,) if only_hint else (0.0, 4.0, -4.0, 9.0, -9.0, 15.0, -15.0, 20.0, -20.0)):
                        tc = max(1.0, lo_, t_hint + off)
                        if tc + d_clip > hi_: continue
                        pr = probe_(tc)
                        if pr is None: continue
                        sc_, cuts_ = pr
                        if cuts_:   # a hard cut inside: start right after it when the rest of the shot is long enough
                            tc2 = tc + cuts_[-1] + 0.05
                            pr2 = probe_(tc2)
                            if pr2 is not None and not pr2[1]: tc, sc_, cuts_ = tc2, pr2[0], []
                        sc_ = sc_ * (0.3 if cuts_ else 1.0)
                        if sc_ > best_sc: best_sc, best_t = sc_, tc
                        if best_sc > 9.0 and not cuts_ and abs(off) <= 4.0: break
                    return best_t if best_sc >= 0 else None      # every probe was black/credits -> caller picks elsewhere
                except Exception:
                    return max(0.0, t_hint)
            def _locked_montage_t(j, k, d, t_hint):
                """Locked scene montage: planned shots keep their time unless unusable (black / blank / credits /
                vision-rejected) or repeating used footage. Replacements come from earlier in the same scene first,
                widening backward / into clean safe footage if needed so no beat is skipped and no credits are used."""
                dur_k = _src_len(srcs[k])
                ok_ = lambda c: (all(abs(float(c) - rx) >= 1.5 for rx in vision_rejected_ts)
                                 and _best_action_ts(srcs[k], c, d, only_hint=True) is not None)
                free_l = lambda c: not any(kk == k and c < b + LOCK_GAP and c + d > a - LOCK_GAP for kk, a, b in used_iv)
                n_pl = len(planned_moments)
                if j < len(moments):
                    c = float(t_hint)
                    if lock_win[3] <= c <= min(lock_win[4], dur_k - 1.0) - d and free_l(c) and ok_(c):
                        log("MN:plantime" if j < n_pl else "MN:locklocal"); return c
                    anchor = c if lock_win[3] <= c <= lock_win[4] else float(planned_moments[min(j, n_pl - 1)][1])
                else:
                    anchor = float(planned_moments[j % n_pl][1]) if n_pl else None
                t_ = montage_local_pick(k, d, lock_win, used_iv, anchor=anchor, ok=ok_)
                if t_ is None:
                    # Widen backward in the same scene before credits, then clean safe footage (never skip beat)
                    back_win = (k, max(1.0, lock_win[3] - 180.0), max(1.0, lock_win[3]),
                                max(1.0, lock_win[3] - 360.0), max(1.0, lock_win[3]))
                    t_ = montage_local_pick(k, d, back_win, used_iv, anchor=lock_win[3], ok=ok_)
                if t_ is None:
                    cands = collect_montage_replacements(k, d, lock_win, used_iv, _safe, _src_len, srcs,
                                                         avoid_ts=vision_rejected_ts, limit=4, round_idx=1)
                    for _, cand_t in cands:
                        if ok_(cand_t):
                            t_ = cand_t; break
                if t_ is None:
                    # No clean replacement found: still cut this beat from the nearest unused non-black footage of the
                    # same scene before the credits; the Gemini pre-join / post-render reviews replace it if needed.
                    ref_ = anchor if anchor is not None else float(t_hint)
                    t_ = nearest_nonblack_before(k, d, ref_, lock_win, used_iv, _safe, _src_len, srcs)
                    log("MN:nearfill")
                log("MN:lockfill")
                return t_
            if mon_t0 is None: mon_t0 = tpos
            if explicit and mon_it:
                tot_h = sum(holds); sc_h = (mon_it[3] / tot_h) if tot_h > mon_it[3] + 0.05 else 1.0
                grid = [mon_start]
                for h_ in holds: grid.append(grid[-1] + h_ * sc_h)
                log("MN:plan")
            elif any(h > 0 for h in holds) and len(grid) > 2:   # slower "scene" shots: plan hold_sec keeps one shot over several beats
                g_, i_, j_ = [grid[0]], 0, 0
                while i_ < len(grid) - 1:
                    h_ = holds[j_] if j_ < len(holds) else 0.0
                    i2 = i_ + 1
                    while h_ > 0 and i2 < len(grid) - 1 and grid[i2] - grid[i_] < h_ - 0.1: i2 += 1
                    g_.append(grid[i2]); i_ = i2; j_ += 1
                grid = g_; log("MN:hold")
            for j in range(len(grid) - 1):
                d = grid[j + 1] - grid[j]
                if d < 0.2: continue
                k, t = moments[j % len(moments)]
                _safe_cur = _safe(k)
                if explicit and j < len(moments):
                    # planned shot: use the plan's exact time (no +-20 s "best action" relocation, no repeat shuffling)
                    k, t = moments[j]
                    d_j = grid[j + 1] - grid[j]
                    if d_j < 0.2: continue
                    sp_ = specs[j] if j < len(specs) else {}
                    slow_ = float(sp_.get("slow_mo") or 1.0)
                    nxt_tr = (specs[j + 1].get("transition") if j + 1 < len(specs) and j + 1 <= len(grid) - 2 else "cut") or "cut"
                    tail_ = XF_SEC if nxt_tr == "crossfade" else 0.0
                    t = max(0.0, float(t))
                    # BiBi Dec 18: GoT had a short post-credit clip. Planned montage shots must stay out of the
                    # opening and the ending (credits / post-credits), and must not show credit text.
                    lo_e, hi_e = _safe_cur
                    if not (lo_e <= t and t + d_j <= hi_e):
                        t = _clamp(k, t, d_j); log("MN:edge")
                    # _best_action_ts returns None when the spot is black or shows credit text.
                    pr_ = _best_action_ts(srcs[k], t, d_j, only_hint=True)
                    if pr_ is None:
                        alt_ = None
                        for q3 in range(30):
                            cand_ = lo_e + ((q3 * 0.6180339887 + j * 0.137) % 1.0) * max(1.0, hi_e - lo_e - d_j)
                            if _free(k, cand_, d_j) and _best_action_ts(srcs[k], cand_, d_j) is not None:
                                alt_ = _best_action_ts(srcs[k], cand_, d_j); break
                        if alt_ is not None:
                            t = alt_; log("MN:nointro")
                    if shot_credit_card(srcs[k], t, d_j):
                        cands_e = collect_montage_replacements(k, d_j, lock_win, used_iv, _safe, _src_len, srcs,
                                                               avoid_ts=vision_rejected_ts + [t], limit=6, round_idx=0)
                        if cands_e:
                            t = cands_e[0][1]; log("MN:swap")
                        else:
                            t = nearest_nonblack_before(k, d_j, t, lock_win, used_iv, _safe, _src_len, srcs)
                            log("MN:nearfill")
                    g_ = grade
                    if drop_grade and drop_at is not None and grid[j] >= drop_at - 0.05: g_ = grade_of(drop_grade)
                    QA.setdefault("montage_src_t", []).append(round(t, 1))
                    p = os.path.join(WORK, f"m{j}.mp4")
                    info = box_segment(srcs[k], t, d_j, infos[k][1], infos[k][2], mode, "auto_face", L, g_, sharp, p, f"m{j}",
                                       slow=slow_, zoom=sp_.get("zoom"), fx=sp_.get("fx"), tail=tail_)
                    segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
                    shot_meta.append({"path": p, "t0": tpos, "dur": d_j, "transition": sp_.get("transition") or "cut", "tail": tail_,
                                      "grade_drop": g_ is not grade})
                    montage_beats.append({"seg_idx": len(segs) - 1, "j": j, "k": k, "t": t, "d": d_j,
                                          "t0": tpos, "t1": tpos + d_j, "path": p, "explicit": True,
                                          "sp": sp_, "grade": g_, "slow": slow_, "tail": tail_,
                                          "src_t_idx": len(QA["montage_src_t"]) - 1})
                    used_iv.append((k, float(t), float(t) + float(d_j)))
                    tpos += d_j
                    continue
                if lock_win and lock_win[0] == k:
                    t_hint_l = t
                    t = _locked_montage_t(j, k, d, t)
                    if t is None:      # never skip a montage beat
                        t = nearest_nonblack_before(k, d, t_hint_l, lock_win, used_iv, _safe, _src_len, srcs)
                        log("MN:nearfill")
                    QA.setdefault("montage_src_t", []).append(round(t, 1))
                    used_iv.append((k, t, t + d)); _co(k)["shots"].append(round(float(t), 2))
                    p = os.path.join(WORK, f"m{j}.mp4")
                    info = box_segment(srcs[k], t, d, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"m{j}", ramp=False)
                    segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
                    QA["faces"].setdefault("montage", []).extend({"kind": x["kind"], "w": x["w"], "faces": x["faces"], "cut": x["cut_faces"]} for x in info)
                    d_real_m = real_dur(p, d)
                    montage_beats.append({"seg_idx": len(segs) - 1, "j": j, "k": k, "t": t, "d": d,
                                          "t0": tpos, "t1": tpos + d_real_m, "path": p, "explicit": False,
                                          "sp": {}, "grade": grade, "slow": 1.0, "tail": 0.0,
                                          "src_t_idx": len(QA["montage_src_t"]) - 1})
                    tpos += d_real_m
                    continue
                if j >= len(moments):   # moments used up: spread fresh unique picks over the whole safe range (no +2.5 s loop)
                    lo_g, hi_g = _safe_cur
                    t = lo_g + ((j * 0.6180339887 + 0.137 * (j // len(moments))) % 1.0) * max(1.0, hi_g - lo_g - d)
                tcl_ = _clamp(k, t, d)
                # BiBi Dec 18: a montage shot written in the plan keeps the plan's own time. It is checked once
                # for black frames or credit text. Only if that spot is unusable, or repeats footage already used,
                # does the search around it run. This also avoids probing up to 9 nearby spots for every shot.
                t = None
                if j < len(moments) and _safe_cur[0] <= tcl_ <= _safe_cur[1] - d and _free(k, tcl_, d):
                    t = _best_action_ts(srcs[k], tcl_, d, only_hint=True)
                    if t is not None:
                        t = tcl_; log("MN:plantime")
                if t is None:
                    t = _best_action_ts(srcs[k], tcl_, d)
                if t is None: t = tcl_ + 9999.0       # forces a fresh pick below
                tries = 0
                while (not _free(k, t, d) or not (_safe_cur[0] <= t <= _safe_cur[1] - d)) and tries < 40:
                    t = _clamp(k, t + 3.1 + (tries % 3), d); tries += 1
                if not _free(k, t, d) or t > _safe_cur[1] - d:      # fresh action footage elsewhere, still inside the safe range
                    lo_, hi_ = _safe_cur; q = 0; tt = None
                    while q < 60 and (tt is None or not _free(k, tt, d)):
                        tt = _best_action_ts(srcs[k], lo_ + ((q + j) * 0.6180339887 % 1.0) * max(1.0, hi_ - lo_ - d), d); q += 1
                    if tt is None or not _free(k, tt, d):      # last resort: plain unique spot, never a repeat
                        for q2 in range(200):
                            tt = lo_ + ((q2 * 0.381966 + j * 0.7548) % 1.0) * max(1.0, hi_ - lo_ - d)
                            if _free(k, tt, d) and _best_action_ts(srcs[k], tt, d) is not None: break
                    t = tt if tt is not None else _clamp(k, t, d)
                    log("MN:fresh")
                if shot_credit_card(srcs[k], t, d):
                    cands_s = collect_montage_replacements(k, d, lock_win, used_iv, _safe, _src_len, srcs,
                                                           avoid_ts=vision_rejected_ts + [t], limit=6, round_idx=1)
                    if cands_s:
                        t = cands_s[0][1]; log("MN:swap")
                    else:
                        t = nearest_nonblack_before(k, d, t, lock_win, used_iv, _safe, _src_len, srcs)
                        log("MN:nearfill")
                QA.setdefault("montage_src_t", []).append(round(t, 1))
                used_iv.append((k, t, t + d)); _co(k)["shots"].append(round(float(t), 2))
                p = os.path.join(WORK, f"m{j}.mp4")
                info = box_segment(srcs[k], t, d, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"m{j}", ramp=False)
                segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
                QA["faces"].setdefault("montage", []).extend({"kind": x["kind"], "w": x["w"], "faces": x["faces"], "cut": x["cut_faces"]} for x in info)
                d_real_m = real_dur(p, d)
                montage_beats.append({"seg_idx": len(segs) - 1, "j": j, "k": k, "t": t, "d": d,
                                      "t0": tpos, "t1": tpos + d_real_m, "path": p, "explicit": False,
                                      "sp": {}, "grade": grade, "slow": 1.0, "tail": 0.0,
                                      "src_t_idx": len(QA["montage_src_t"]) - 1})
                tpos += d_real_m
            mon_t1 = tpos
            if mon_t0 is not None:
                QA["montage_span"] = [round(mon_t0, 2), round(mon_t1, 2)]
    total = tpos
    # ---- voiceover cues over the montage
    cue_q = []
    for c in [mm for mm in (fb.get("moments") or []) if mm.get("dialogue") and mon_it]:
        k = key(c.get("episode")); Ls = subs_of(k)
        ap = R.ts(c.get("timestamp_or_dialogue") or "") if c.get("timestamp_or_dialogue") else None
        m = (esub_match_block(Ls, c["dialogue"], None, ap, [0.08, 0.15], 6) if _esub_src(srcs[k]) else
             match_block(srcs[k], Ls, c["dialogue"], None, ap, [0.08, 0.15], 6))
        q = {"cue": c["dialogue"][:80], "tried": m.get("tried"), "status": "verified" if m["verified"] else ("unverified" if m.get("unverified") else "FAILED"),
             "method": m.get("method"), "closest_start": m.get("closest_start")}
        if m.get("st") is not None and (m["verified"] or m.get("unverified")):
            d = m["en"] - m["st"]
            at = min(max(mon_start + 0.5, (tl_beats[1] if len(tl_beats) > 1 else mon_start + 1.0)), max(mon_start, total - d - 0.3))
            put_audio(srcs[k], m["st"], d, at)
            caps, ni = ([(a, b, w) for a, b, w in (m.get("cues") or []) if a < d - 0.05], 0) if _esub_src(srcs[k]) else align(m["caption"], m["ws"], d)
            if m.get("unverified") and m.get("cues") and (not caps or ni / max(1, len(m["caption"])) > 0.4):
                caps = [(a, b, w) for a, b, w in m["cues"] if a < d - 0.05]
            dlg_windows.append((at, at + d, 0.6))     # VO over montage: audio only, no captions (lips don't match)
            q.update({"heard": m["heard"], "at": round(at, 2)})
            log("VO:ok" if m["verified"] else "VO:u")
        else:
            log("VO:x")
        cue_q.append(q)
    QA["voiceover"] = cue_q
    def _recut_dialogue_beat(db, nk, nt):
        """Guard repair of a dialogue beat: same planned dialogue, clean footage. Picture AND voice come from the
        new spot together (lips stay in sync); the beat keeps its length, so the timeline and the song never move."""
        nonlocal afin
        p_ = db["path"]; dur_ = float(db["dur"])
        box_segment(srcs[nk], nt, dur_, infos[nk][1], infos[nk][2], mode, "auto_face", L, db.get("grade") or grade, sharp, p_,
                    "dg%d" % int(db.get("seg_idx") or 0), push=bool(db.get("push")))
        a = np.array(vocals48(srcs[nk], nt, dur_), np.float32)
        fr = a[: len(a) // 480 * 480].reshape(-1, 480, 2); e = np.sqrt((fr ** 2).mean(axis=(1, 2)))
        act = e[e > 10 ** (-45 / 20)]
        if len(act):
            g = 10 ** (-18 / 20) / float(np.sqrt((act ** 2).mean()))
            a *= min(g, 0.98 / max(1e-6, float(np.abs(a).max())))
        i0 = int(float(db["t0"]) * SR); i1 = min(len(dlg_), i0 + int(round(dur_ * SR)), i0 + len(a))
        if i1 > i0:
            dlg_[i0:i1] = a[: i1 - i0]
        (dlg_ + mus).astype(np.float32).tofile(wav)
        afin = loud_chain(wav)
        db["k"] = nk; db["src_t"] = float(nt)
        _retime_repaired_beat(db, nk, nt, dur_)

    def _retime_repaired_beat(db, nk, nt, dur_):
        """Captions of a repaired dialogue beat come from the NEW footage's own audio / subtitles, so they sit on
        the words actually spoken there (the old beat's caption times belonged to the old footage)."""
        caps_ = db.pop("_repair_caps", None)
        if caps_ is None:
            Ls_, o_ = real_subs(nk)
            ok_, caps_ = repair_captions_for_candidate(srcs[nk], nt, dur_, Ls_, o_, esub=_esub_src(srcs[nk]))
            if not ok_:
                raise _RepairCapsFailed()
        try:
            swap_beat_words(words, db["t0"], db["t1"], caps_, phrase=_esub_src(srcs[nk]))
            db["beat_caps"] = " ".join(str(w) for _a, _b, w in caps_)
            if _CAP_REBUILD.get("fn"):
                _CAP_REBUILD["fn"]()
            QA.setdefault("credits_guard_caps", []).append({"beat": round(float(db["t0"]), 2), "words": len(caps_)})
            log("CG:dcap")
        except Exception as e:
            note(stage="guard_caption_retime", err=type(e).__name__)
            raise _RepairCapsFailed() from e

    _CAP_REBUILD = {}

    def _dialogue_audio_ok(k, t, db):
        """The file's own subtitles / audio confirm the planned line at t."""
        text = str(db.get("_probe_text") or db.get("text") or "").strip()
        if not text:
            return False
        Ls_, _o = real_subs(k)
        if _esub_src(srcs[k]):
            m_ = esub_match_block(Ls_, text, db.get("end_text") or None, t + 0.3, [0.08, 0.15], 6)
        else:
            m_ = match_block(srcs[k], Ls_, text, db.get("end_text") or None, t + 0.3, [0.08, 0.15], 6)
        return bool(m_.get("st") is not None and (m_.get("verified") or m_.get("unverified")) and abs(float(m_["st"]) - t) < 4.0)

    def _spot_vision_ok(k, t, d):
        """Gemini looks at a candidate spot; False only when it surely shows logo / intro / trailer / credits."""
        import ai_scene_finder as AISF
        if not AISF.keys()["gemini"] or os.environ.get("VISION_VET", "1") == "0":
            return None
        p_ = os.path.join(WORK, "cg_cand.jpg")
        try:
            r_ = extract_shot_strip(srcs[k], t, d, p_)
            if not r_:
                return None
            res_ = AISF.classify_footage_with_vision([("R0", r_)])
            v_ = (res_ or {}).get("R0")
            return None if v_ is None else (not v_["bad"])
        finally:
            try: os.remove(p_)
            except Exception: pass

    def _dialogue_caps_for(db, nk, nt, dur_):
        Ls_, o_ = real_subs(nk)
        return repair_captions_for_candidate(srcs[nk], nt, dur_, Ls_, o_, esub=_esub_src(srcs[nk]))

    def _find_dialogue_footage(db, dur_):
        return find_clean_dialogue_footage(db, srcs, lambda k_: real_subs(k_)[0], used_iv, dur_,
                                           audio_check=_dialogue_audio_ok, vision_ok=_spot_vision_ok,
                                           piece_line_fn=piece_line_of, many=True, beats=dialogue_beats)

    def _recut_montage_beat(mb, nk, nt):
        j_ = mb["j"]; p_ = mb["path"]; d_ = mb["d"]; g_ = mb["grade"]
        if mb.get("explicit"):
            sp_ = mb.get("sp") or {}
            box_segment(srcs[nk], nt, d_, infos[nk][1], infos[nk][2], mode, "auto_face", L, g_, sharp, p_, f"m{j_}",
                        slow=mb.get("slow") or 1.0, zoom=sp_.get("zoom"), fx=sp_.get("fx"), tail=mb.get("tail") or 0.0)
        else:
            box_segment(srcs[nk], nt, d_, infos[nk][1], infos[nk][2], mode, "auto_face", L, g_, sharp, p_, f"m{j_}", ramp=False)
        mb["k"] = nk; mb["t"] = float(nt)
        used_iv.append((nk, float(nt), float(nt) + float(d_)))
        si = mb.get("src_t_idx")
        if si is not None and si < len(QA.get("montage_src_t") or []):
            QA["montage_src_t"][si] = round(float(nt), 1)

    if montage_beats and not plan.get("exact_cuts"):
        try:
            gemini_review_and_repair_montage(
                plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                _safe, _src_len, _recut_montage_beat, avoid_ts=vision_rejected_ts
            )
        except Exception as e:
            log(f"ER:x:{type(e).__name__}")

    tl = os.path.join(WORK, "box_tl.mp4")
    def _join_tl():
        if shot_meta and len(shot_meta) == len(segs) and any(m_["transition"] in ("flash", "crossfade") for m_ in shot_meta):
            _join_fx(shot_meta, tl); log("C:fx")
        else:
            R.assemble(segs, tl); log("C:ok")
    _join_tl()
    try:
        tl_dur = float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", tl],
            text=True, timeout=20).strip())
        if 1.0 < tl_dur < total:
            total = tl_dur
    except Exception:
        pass
    # ---- audio mix (numpy): continuous background music from 0s (never dead silence before montage)
    n = int(total * SR); dlg_ = dlg[:n]
    if len(dlg_) < n:
        dlg_ = np.concatenate([dlg_, np.zeros((n - len(dlg_), 2), np.float32)])
    # Song plays straight through from the plan's start second (0 = song start): no intro tiling to chase the
    # beat drop, no restart at the montage, no loop of a short song.
    mus = song_bed(song, float(song_p.get("start_sec") or 0), n, SR, 2)
    t = np.arange(n) / SR; wgt = np.zeros(n, np.float32)
    att, rel = 0.30, 0.65            # BiBi Dec 17: music glides down before a line and eases back after it (no jumps)
    def _ss(x): x = np.clip(x, 0, 1); return (x * x * (3 - 2 * x)).astype(np.float32)
    # (no per-line ducking any more: dlg_windows only feed QA)
    if mon_t0 is None:            # no montage: steady medium bed under the whole edit
        wgt[:] = 1.0
    else:                         # steady medium bed everywhere except the montage; smooth rise into it, smooth settle after it
        wgt = np.maximum(wgt, _ss((mon_t0 + 0.06 - t) / RISE_SEC))
        if mon_t1 is not None and mon_t1 < total - 0.5:
            wgt = np.maximum(wgt, _ss((t - (mon_t1 - 0.1)) / 0.8))
    gdb = mon_db + (dlg_db - mon_db) * wgt
    # (no +2 dB drop punch any more: the montage entry is one smooth rise)
    env = (10 ** (gdb / 20)).astype(np.float32)
    env *= np.clip(t / 0.4, 0, 1) * np.clip((total - t) / 1.2, 0, 1)
    dm0 = wgt >= 0.999
    if dm0.any():   # guarantee speech sits >= 12 dB above the ducked music
        sp = dlg_[dm0]; frs = sp[: len(sp) // 480 * 480].reshape(-1, 480, 2); ee = np.sqrt((frs ** 2).mean(axis=(1, 2)))
        act = ee[ee > 10 ** (-45 / 20)]
        if len(act):
            d_db = 20 * np.log10(float(np.sqrt((act ** 2).mean())) + 1e-9)
            m_db = 20 * np.log10(float(np.sqrt(((mus[dm0] * env[dm0, None]) ** 2).mean())) + 1e-9)
            extra = min(0.0, (d_db - SPEECH_OVER_MUSIC_DB) - m_db)
            env *= (10 ** (extra * wgt / 20)).astype(np.float32)
            QA["audio_fix_db"] = round(extra, 1)
    mus *= env[:, None]
    def rms_db(x):
        if len(x) >= 480:
            fr = x[: len(x) // 480 * 480].reshape(-1, 480, x.shape[1]); e = np.sqrt((fr ** 2).mean(axis=(1, 2)))
            e = e[e > 10 ** (-60 / 20)]
            if len(e): return round(float(20 * np.log10(np.sqrt((e ** 2).mean()) + 1e-9)), 1)
        return -99.0
    dm = np.zeros(n, bool)
    for a, b, kk in dlg_windows:
        if kk >= 1: dm[int(a * SR):int(b * SR)] = True
    mm_ = ~dm
    QA["audio"] = {"dialogue_rms_db": rms_db(dlg_[dm]), "music_under_dialogue_rms_db": rms_db(mus[dm]),
                   "music_montage_rms_db": rms_db(mus[mm_]) if mm_.any() else None}
    QA["audio"]["dialogue_minus_music_db"] = round(QA["audio"]["dialogue_rms_db"] - QA["audio"]["music_under_dialogue_rms_db"], 1)
    if QA.get("vox_blocks"):
        QA["audio"]["vox_blocks"] = QA["vox_blocks"]
        QA["audio"]["vox_dialogue_rms_db"] = round(float(statistics.median([r_["vox_rms_db"] for r_ in QA["vox_blocks"]])), 1)
        if not dm.any() and QA["audio"]["dialogue_rms_db"] <= -90.0:     # no caption speech windows -> use the per-block voice level
            QA["audio"]["dialogue_rms_db"] = QA["audio"]["vox_dialogue_rms_db"]
    mix = dlg_ + mus
    wav = os.path.join(WORK, "mix.f32")
    mix.astype(np.float32).tofile(wav)
    afin = loud_chain(wav)
    # ---- captions (Skywalker look) in the lower part of the box / just below it, never over faces
    ass = os.path.join(WORK, "caps.ass"); sky = False
    if L["full"]: pt, pb = int(CH * 0.54), int(CH * 0.70)      # ~55-65 % height, inside the picture
    else: pt, pb = by + int(bh * 0.55), by + bh                  # lower part of the video area (lowest free slot is used)
    lay = {"plate_x": 0, "plate_y": pt // 2, "plate_w": bw // 2, "plate_h": (pb - pt) // 2}
    def faces_at(tt):
        best = min(faces_tl, key=lambda z: abs(z[0] - tt), default=(0, []))
        return best[1] if abs(best[0] - tt) < 0.5 else []
    words = drop_repeated_phrases(words)
    QA["caption_repeat_count"] = count_repeated_phrases(words)
    QA["checks"]["lipsync"] = {"blocks": len(QA["sync"]), "fixed": sum(1 for x in QA["sync"] if x.get("fixed"))}
    lg = logo_spec(L, tl)
    # BiBi Dec 19 (sync fix): median caption-vs-speech offset per caption-timing source. The encrypted
    # QA report now shows which timing path drifts in future renders (was invisible before).
    _by_src = {}
    for _row in QA["sync"]:
        if _row.get("median_ms") is not None:
            _by_src.setdefault(str(_row.get("timing")), []).append(float(_row["median_ms"]))
    QA["sync_by_timing"] = {k_: round(statistics.median(v_), 1) for k_, v_ in sorted(_by_src.items())}
    if any(v_ > 250 for v_ in QA["sync_by_timing"].values()): log("SY:warn")
    if (plan.get("caption") or {}).get("style", "serif_keyword_glow") == "serif_keyword_glow" and not L["full"]:
        try:
            import kw_caps as KW
            pr = KW.pic_rows(tl, bh)
            cap_ = plan.get("caption") or {}
            hl = {w: "#%02X%02X%02X" % _rgb((cap_.get("highlight_colors") or {}).get(str(w).upper(), KW.PALETTE[i % len(KW.PALETTE)]))
                  if (cap_.get("highlight_colors") or {}).get(str(w).upper()) else KW.PALETTE[i % len(KW.PALETTE)]
                  for i, w in enumerate(cap_.get("highlight_words") or [])}
            def faces_px(tt):
                return [(f[0] * 2, f[1] * 2, f[2] * 2, f[3] * 2) for f in faces_at(tt)]
            QA["captions"] = KW.build(words, ass, (bx, by, bw, bh), pr, faces_px, hl, CW, CH, fx=cap_.get("fx") or os.environ.get("CAPTION_FX") or "minimal_pro",
                                     side_clear=(lg or {}).get("clear", 0),
                                     phrase_mode=False)
            QA["checks"]["captions"] = (QA["captions"] or {}).get("layout_qa") or {"ok": True}
            sky = True; log("CAP:kw")
        except Exception as e:
            note(stage="kwcaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    try:
        if sky: raise StopIteration
        import sys
        sys.path.insert(0, os.path.join(ROOT, "skycaps"))
        import dialogue_caps as DC
        from pathlib import Path
        import caption_rotation as CRot
        sty = CRot.STYLES.get((plan.get("caption") or {}).get("sky_style") or "P07") or CRot.STYLES["P07"]
        DC.place = _center_place
        rr = DC.build(words, total, lay, faces_at=faces_at, out_ass=Path(ass), shots=shots_tl, style=sty)
        sky = bool(rr); log("CAP:sky" if sky else "CAP:none")
        if sky:
            _recolor(ass, plan.get("caption") or {})
        if sky:   # full crisp mobile-readable Skywalker caption size
            pass
    except StopIteration:
        pass
    except Exception as e:
        note(stage="skycaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    if not sky:
        R.make_ass([(w["t0"], w["t1"], w["word"]) for w in words], "", [], "glow", bh, ass, False); log("CAP:fb")
    def _rebuild_caps_after_repair():
        words[:] = drop_repeated_phrases(words)
        if sky and os.path.exists(ass):
            os.remove(ass)
        try:
            if (plan.get("caption") or {}).get("style", "serif_keyword_glow") == "serif_keyword_glow" and not L["full"]:
                import kw_caps as KW
                KW.build(words, ass, (bx, by, bw, bh), KW.pic_rows(tl, bh), faces_px, hl, CW, CH,
                         fx=cap_.get("fx") or os.environ.get("CAPTION_FX") or "minimal_pro",
                         side_clear=(lg or {}).get("clear", 0), phrase_mode=False)
                return
        except Exception as e:
            note(stage="kwcaps_repair", err=type(e).__name__)
        try:
            import sys
            sys.path.insert(0, os.path.join(ROOT, "skycaps"))
            import dialogue_caps as DC
            from pathlib import Path
            import caption_rotation as CRot
            sty = CRot.STYLES.get((plan.get("caption") or {}).get("sky_style") or "P07") or CRot.STYLES["P07"]
            DC.place = _center_place
            if DC.build(words, total, lay, faces_at=faces_at, out_ass=Path(ass), shots=shots_tl, style=sty):
                _recolor(ass, plan.get("caption") or {}); return
        except Exception as e:
            note(stage="skycaps_repair", err=type(e).__name__)
        R.make_ass([(w["t0"], w["t1"], w["word"]) for w in words], "", [], "glow", bh, ass, False)
    _CAP_REBUILD["fn"] = _rebuild_caps_after_repair
    # ---- hook: white bar at the very top of the canvas (fullscreen) / box touching the top of the video (landscape)
    hook_in = []; hook_f = ""
    if hook_png:
        hy = 0 if L["full"] else by - hh
        hook_in = ["-loop", "1", "-i", hook_png]; hook_f = f"[c2][2:v]overlay=0:{hy}:shortest=1[c3];"
        QA["layout"]["hook"] = [0, hy, CW, hh, "gap_to_video_px", 0]; log("TH:ok")
    wm_out = "c3"
    logo_in, logo_f = [], ""
    if lg:      # small transparent SKYWALKER mark under the captions layer
        logo_in = ["-i", lg["png"]]
        logo_f = f"[c3][{2 + (1 if hook_in else 0)}:v]overlay={lg['x']}:{lg['y']}:format=auto[c3l];"; wm_out = "c3l"
    # ---- box effects (content only): punch zoom + shake + flash on montage beats; bg/hook stay still
    fx = [b for b in tl_beats if mon_start + 0.05 <= b <= total][:60]
    zen = "+".join(f"between(t,{b:.3f},{b + 0.16:.3f})" for b in fx) or "0"
    zw, zh = int(bw * 1.07) // 2 * 2, int(bh * 1.07) // 2 * 2
    boxfx = "[0:v]split=2[bx0][v2];"   # clean cuts only (no bounce/shake/glitch)
    boxfx += "[bx0]null[box];"          # no white flash / flashback look (BiBi)
    bg = (f"[v2]scale=540:960:force_original_aspect_ratio=increase,crop=540:960,boxblur=24:3,eq=brightness=-0.14:saturation=0.80:contrast=0.95,scale={CW}:{CH},setsar=1[bg];"
          if bg_mode(plan) == "blur" else f"[v2]scale={CW}:{CH},setsar=1,drawbox=c=black:t=fill[bg];")
    fc = (boxfx + bg + f"[bg][box]overlay={bx}:{by}[c2];" + (hook_f if hook_f else "[c2]null[c3];") + logo_f +
          f"[{wm_out}]ass={ass}:fontsdir=skycaps/remotion/public/fonts,setsar=1,setdar=9/16,fps={FPS},format=yuv420p[vout];"
          f"[1:a]{afin}[aout]")
    def _render_final():
        run(["ffmpeg", "-y", "-v", "error", "-i", tl, "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", wav, *hook_in, *logo_in,
             "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-aspect", "9:16", "-shortest", "-t", f"{total:.3f}",
             "-c:v", "libx264", "-preset", "faster", "-threads", "0", "-profile:v", "high", "-level", "5.2", "-b:v", "35M", "-maxrate", "40M", "-bufsize", "70M",
             "-g", "120", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", out_path])
    try:
        _render_final()
        log("X:ok")
        if montage_beats and not plan.get("exact_cuts"):
            try:
                verify_and_repair_final_video(
                    out_path, plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                    _safe, _src_len, L.get("box"), _recut_montage_beat,
                    lambda: (_join_tl(), _render_final())
                )
            except Exception as e:
                log(f"FV:x:{type(e).__name__}")
        try:
            guard_final_footage(out_path, plan, srcs, dialogue_beats, montage_beats, lock_win, used_iv,
                                _safe, _src_len, L.get("box"), _recut_montage_beat,
                                lambda: (_join_tl(), _render_final()),
                                dlg_recut_fn=_recut_dialogue_beat, dlg_find_fn=_find_dialogue_footage,
                                spot_vision_ok=_spot_vision_ok, dlg_caps_fn=_dialogue_caps_for)
        except RuntimeError:
            raise
        except Exception as e:
            # the check itself broke: never deliver an unchecked edit that may still hold credits / intro footage
            log(f"CG:x:{type(e).__name__}")
            raise RuntimeError("credits/intro/trailer footage remains: footage check could not finish") from e
    finally:
        for p in segs + [tl, wav]:
            try:
                if os.path.exists(p): os.remove(p)
            except Exception:
                pass
    qa_frames(out_path, total, L)
    if plan.get("_song_fallback"): QA["song"] = "fallback"
    note(stage="qa", **QA)
    note(stage="render", total=round(total, 2), blocks=len(clips), montage_cuts=len(grid) - 1, tempo=round(tempo, 1))
    return total


# ---------------- exact same-as-reference cuts (BiBi Dec 20) ----------------

# ---------------- planned dialogue of exact-copy cuts + caption re-timing after a dialogue repair (BiBi Dec 24) ------
_CREDITISH = re.compile(r"\b(directed|produced|written|executive|producer|producers|production|starring|copyright|"
                        r"presents|studios?|music by|edited by|cast|screenplay|all rights reserved)\b", re.I)


def _ts_sec(v):
    try:
        if v is None or v == "":
            return None
        if isinstance(v, (int, float)):
            return float(v)
        parts = [float(x) for x in str(v).strip().split(":")]
        s = 0.0
        for p in parts:
            s = s * 60 + p
        return s
    except Exception:
        return None


def plan_dialogue_scenes(plan):
    """Planned dialogue scenes of a plan: [{"start", "end", "approx"}] (normalized scenes, else raw timeline blocks)."""
    out = []
    for s in (plan or {}).get("scenes") or []:
        if not isinstance(s, dict):
            continue
        a = str(s.get("dialogue_start_text") or s.get("dialogue_start") or s.get("dialogue") or "").strip()
        if a:
            out.append({"start": a, "end": str(s.get("dialogue_end_text") or s.get("dialogue_end") or "").strip(),
                        "approx": _ts_sec(s.get("approx_time"))})
    if not out:
        for b in (plan or {}).get("timeline") or []:
            if isinstance(b, dict) and b.get("type") == "dialogue_clip" and str(b.get("dialogue_start") or "").strip():
                out.append({"start": str(b["dialogue_start"]).strip(), "end": str(b.get("dialogue_end") or "").strip(),
                            "approx": _ts_sec(b.get("approx_time"))})
    return out


def _cut_own_line(c):
    for key in ("own_line", "dialogue", "dialogue_start", "dialogue_start_text", "line", "text"):
        v = (c or {}).get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    v = (c or {}).get("lines")
    if isinstance(v, list):
        v = " ".join(str(x).strip() for x in v if str(x).strip())
    return v.strip() if isinstance(v, str) and v.strip() else ""


def _line_sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0
    try:
        from rapidfuzz import fuzz
        return max(fuzz.partial_ratio(a, b), fuzz.token_set_ratio(a, b))
    except Exception:
        import difflib
        return int(100 * difflib.SequenceMatcher(None, a, b).ratio())


def _caps_are_planned(caps_text, scenes, own=""):
    """True when the words of a cut belong to a planned dialogue (so they are the dialogue, not credits text)."""
    t = str(caps_text or "").strip()
    if not t or _CREDITISH.search(t):
        return False
    refs = [own] + [s["start"] for s in scenes] + [s["end"] for s in scenes if s.get("end")]
    return any(r and _line_sim(t, r) >= 72 for r in refs)


def _scene_of_cut(cuts, i, scenes, subs_text=None):
    """Index of the planned scene a dialogue cut belongs to: by source time vs scene approx times, else by the
    nearest neighbouring cut that could be placed, else by edit order."""
    if not scenes:
        return None
    if isinstance(cuts, list) and isinstance(getattr(cuts, "scene_fix", None), dict) and i in cuts.scene_fix:
        return cuts.scene_fix[i]
    placed = {}
    for j, c in enumerate(cuts):
        if c["kind"] != "dialogue":
            continue
        best = None
        for si, s in enumerate(scenes):
            if s.get("approx") is None:
                continue
            dd = float(c["st"]) - float(s["approx"])
            # a cut of a scene starts a little before its first line or anywhere inside the scene
            score = abs(dd) if dd >= -25.0 else abs(dd) + 60.0
            if best is None or score < best[0]:
                best = (score, si, abs(dd))
        if best and best[2] <= 240.0:
            placed[j] = best[1]
    if i in placed:
        return placed[i]
    prev = [placed[j] for j in sorted(placed) if j < i]
    nxt = [placed[j] for j in sorted(placed) if j > i]
    if prev:
        return prev[-1]
    if nxt:
        return nxt[0]
    # no scene could be placed by time: split the dialogue cuts by edit order
    di = [j for j, c in enumerate(cuts) if c["kind"] == "dialogue"]
    if i not in di:
        return 0
    return min(len(scenes) - 1, di.index(i) * len(scenes) // max(1, len(di)))


def piece_line_of(db, scenes=None):
    """The line spoken at the start of a later piece of a tightened dialogue clip, when that piece's own captions
    are the planned dialogue. "" when unknown or when the captions are not dialogue (credits / intro text)."""
    t = str(db.get("beat_caps") or "").strip()
    if not t or _CREDITISH.search(t):
        return ""
    planned = " ".join([str(db.get("text") or ""), str(db.get("end_text") or "")] +
                       [x for s_ in (scenes or []) for x in (s_.get("start", ""), s_.get("end", ""))])
    clip = " ".join(str(w) for _a, _b, w in (db.get("clip_caps") or []))
    if _line_sim(t, planned) >= 70 or (clip and _line_sim(t, clip) >= 85 and len(t.split()) >= 2):
        return " ".join(t.split()[:12])
    return ""


def _subs_near(L, a, b, pad=1.0):
    try:
        return " / ".join(str(r_[2]).strip() for r_ in (L or []) if float(r_[1]) >= a - pad and float(r_[0]) <= b + pad)[:300]
    except Exception:
        return ""


def _confirm_pick_by_source(cuts, spans, i, si, L, span_lines, line):
    """A line picked by the cut's position in the scene is confirmed only when the source file's own subtitles
    around the cut's source time show that same line (the cut's source time is where the planned moment was
    meant to be, or the cut itself). Otherwise the position is uncertain."""
    try:
        c = cuts[i]
        a, b = float(c["st"]), float(c["en"])
        near = [r_ for r_ in (L or []) if float(r_[1]) >= a - 0.6 and float(r_[0]) <= b + 0.3]
        if not near:
            return False
        txt = " ".join(str(r_[2]) for r_ in near)
        if _CREDITISH.search(txt) and not any(_line_sim(str(r_[2]), line) >= 80 for r_ in near):
            return False
        # the line spoken at the cut start: the cue covering the start, else the first cue inside the cut
        at_start = next((r_ for r_ in near if float(r_[0]) - 0.3 <= a <= float(r_[1]) + 0.3), near[0])
        if _line_sim(str(at_start[2]), line) >= 80 or _line_sim(txt, line) >= 85:
            return True
        return False
    except Exception:
        return False


def _scene_lines_for(cuts, spans, i, si, scenes, subs_fn, good):
    """Subtitle lines of the planned scene of cut i, anchored on the planned opening line nearest a good cut of
    that scene (any source), else nearest the scene approx time. -> (L, span_lines) or (L, [])."""
    try:
        L = subs_fn(spans[i][0]) or []
    except Exception:
        L = []
    sc = scenes[si] if si is not None and si < len(scenes) else None
    if not L or not sc:
        return L, []
    anchors = [float(cuts[j]["st"]) for j in range(len(cuts)) if cuts[j]["kind"] == "dialogue" and good[j]
               and _scene_of_cut(cuts, j, scenes) == si]
    if not anchors and sc.get("approx") is not None:
        anchors = [float(sc["approx"])]
    try:
        hits = [(abs(float(L[a_][0]) - t_), a_) for sc_, a_, _b in sub_cands(L, sc["start"], None) if sc_ >= 80 for t_ in anchors]
    except Exception:
        hits = []
    if not hits:
        return L, []
    hits.sort()
    if hits[0][0] > 60.0:
        return L, []
    a0 = hits[0][1]
    e0 = len(L) - 1
    if sc.get("end"):
        try:
            eh = sorted(((abs(float(L[b_][1]) - float(L[a0][0])), b_) for sc_, _a, b_ in sub_cands(L, sc["end"], None)
                         if sc_ >= 80 and b_ >= a0 and 0 <= float(L[b_][0]) - float(L[a0][0]) < 240.0))
            if eh:
                e0 = eh[0][1]
        except Exception:
            pass
    else:
        # no planned end line: the scene runs on while the subtitle lines stay close together
        e0 = a0
        while e0 + 1 < len(L) and float(L[e0 + 1][0]) - float(L[e0][1]) <= 8.0 and float(L[e0 + 1][0]) - float(L[a0][0]) < 240.0:
            e0 += 1
    return L, [r_ for r_ in L[a0:e0 + 1] if str(r_[2]).strip() and not _CREDITISH.search(str(r_[2]))]


def _heard_line_in(heard, lines):
    """The scene subtitle line the cut's own audio says at its start, only when exactly one line fits clearly.
    -> line text or ""."""
    heard = re.sub(r"\s+", " ", str(heard or "")).strip()
    if not heard or _CREDITISH.search(heard) or not lines:
        return ""
    hw = toks(heard)
    if len(hw) < 2:
        return ""
    scored = []
    for idx, r_ in enumerate(lines):
        lw = toks(str(r_[2]))
        if len(lw) < 2:
            continue
        try:
            ratio, first, _last = find_seq(lw, [(0, 0, w) for w in hw])
        except Exception:
            ratio, first = 0.0, None
        if ratio >= 0.75 and first is not None and first <= 2:
            scored.append((ratio, idx, str(r_[2])))
    if not scored:
        return ""
    scored.sort(key=lambda x: (-x[0], x[1]))
    best = scored[0]
    # a second, different line that fits the same audio as well: ambiguous
    for ratio, idx, txt in scored[1:]:
        if _line_sim(txt, best[2]) < 85 and ratio >= best[0] - 0.1:
            return ""
    return re.sub(r"\s+", " ", best[2]).strip()


def _line_index_in(lines, text, t_hint=None):
    best = None
    for idx, r_ in enumerate(lines):
        s_ = _line_sim(str(r_[2]), text)
        if s_ < 75:
            continue
        d_ = abs(float(r_[0]) - t_hint) if t_hint is not None else 0.0
        if best is None or (s_, -d_) > (best[0], -best[1]):
            best = (s_, d_, idx)
    return None if best is None else best[2]


def _bracket_lines(cuts, spans, i, si, scenes, lines, caps_txt, good, confirmed=None):
    """Scene lines that can be spoken at the start of bad cut i, bounded by the neighbouring good cuts (and any
    already-confirmed cuts) of the same scene (the reference keeps the scene order): from the line where the
    previous anchor ends, through the line where the next anchor starts. -> list of candidate line texts."""
    if not lines:
        return []
    same = [j for j in range(len(cuts)) if cuts[j]["kind"] == "dialogue" and _scene_of_cut(cuts, j, scenes) == si]
    prev = [j for j in same if j < i and good[j]]
    nxt = [j for j in same if j > i and good[j]]
    conf = confirmed or {}
    c_prev = [j for j in same if j < i and j in conf]
    c_nxt = [j for j in same if j > i and j in conf]
    lo, hi = 0, len(lines) - 1
    if prev:
        j = prev[-1]
        a, b = float(cuts[j]["st"]), float(cuts[j]["en"])
        inside = [x for x, r_ in enumerate(lines) if float(r_[0]) < b - 0.1 and float(r_[1]) > a + 0.1]
        if inside:
            lo = inside[-1]
            if b >= float(lines[lo][1]) - 0.3 and lo + 1 < len(lines):
                lo += 1                      # the previous good cut finished that line: the next line follows
        else:
            k_ = _line_index_in(lines, caps_txt[j], a)
            if k_ is None:
                return []
            lo = k_
    if nxt:
        j = nxt[0]
        a = float(cuts[j]["st"])
        at = [x for x, r_ in enumerate(lines) if float(r_[0]) - 0.3 <= a <= float(r_[1]) + 0.3]
        k_ = at[0] if at else _line_index_in(lines, caps_txt[j], a)
        if k_ is None:
            return []
        hi = k_
        if a <= float(lines[k_][0]) + 0.3 and k_ - 1 >= 0:
            hi = k_ - 1                      # the next good cut starts on that line: it belongs to that cut
    if c_prev:
        j = c_prev[-1]
        k_j, _so = conf[j]
        lo_c = k_j
        earliest = float(lines[k_j][0]) - 1.0
        gp = [x for x in prev if x < j]
        if gp:
            jp = gp[-1]
            pos_jp, pos_j = same.index(jp), same.index(j)
            earliest = max(earliest, float(cuts[jp]["en"]) + sum(_cut_dur(cuts[x]) for x in same[pos_jp + 1:pos_j]))
        if earliest + _cut_dur(cuts[j]) >= float(lines[k_j][1]) - 0.25 and k_j + 1 < len(lines):
            lo_c = k_j + 1
        lo = max(lo, lo_c)
    if c_nxt:
        j = c_nxt[0]
        k_j, starts_open = conf[j]
        hi_c = k_j
        if starts_open and _cut_dur(cuts[i]) > 0.6 and k_j - 1 >= 0:
            hi_c = k_j - 1
        hi = min(hi, hi_c)
    if not prev and not nxt and not c_prev and not c_nxt:
        return []
    if lo > hi:
        return []
    return [re.sub(r"\s+", " ", str(lines[x][2])).strip() for x in range(lo, hi + 1)]


def _cut_dur(c):
    return float(c["en"]) - float(c["st"])


def _line_index_at_start(lines, t, lead=1.0):
    """Index of the scene subtitle line spoken at source time t, or None in a long pause or an overlap.
    A cut that starts in a short pause just before a line (lead-in) speaks that next line."""
    cov = [x for x, r_ in enumerate(lines) if float(r_[0]) - 0.15 <= t <= float(r_[1])]
    if len(cov) == 1:
        return cov[0]
    if len(cov) > 1:
        strict = [x for x in cov if float(lines[x][0]) <= t <= float(lines[x][1])]
        if len(strict) == 1:
            return strict[0]
        if not strict:
            return min(cov, key=lambda y: float(lines[y][0]))     # lead-in just before the next line
        return None
    nxt = [x for x, r_ in enumerate(lines) if float(r_[0]) > t]
    if nxt:
        x = min(nxt, key=lambda y: float(lines[y][0]))
        if float(lines[x][0]) - t <= lead:
            return x
    return None



def _possible_start_window(cuts, spans, i, si, scenes, lines, good):
    """Earliest and latest source time (scene timeline) at which bad dialogue cut i can start, bounded by the
    neighbouring good cuts of the same scene (or the scene opening on the left). Between the anchors the
    reference keeps the source order and never goes back, and skipped footage only moves a cut later, so the
    cut starts between: left anchor end + the durations of the cuts in between, and right anchor start - the
    durations of the cuts from this one up to the right anchor. -> (lo, hi) or None."""
    if not lines:
        return None

    def src_of(j):
        try:
            return spans[j][0]
        except Exception:
            return None

    same = [j for j in range(len(cuts)) if cuts[j]["kind"] == "dialogue" and _scene_of_cut(cuts, j, scenes) == si]
    if i not in same:
        return None
    pos = same.index(i)

    def run_ok(a_j, b_j, ref):
        # between two anchors only dialogue cuts of this scene, all from the anchor's source
        for x in range(a_j + 1, b_j):
            if cuts[x]["kind"] != "dialogue" or x not in same:
                return False
        return all(src_of(x) == ref for x in range(a_j, b_j + 1))

    prev = [p_ for p_ in range(pos - 1, -1, -1) if good[same[p_]]]
    nxt = [q_ for q_ in range(pos + 1, len(same)) if good[same[q_]]]
    lo = hi = None
    if prev:
        jp = same[prev[0]]
        if run_ok(jp, i, src_of(jp)):
            lo = float(cuts[jp]["en"]) + sum(_cut_dur(cuts[x]) for x in same[prev[0] + 1:pos])
    if nxt:
        jq = same[nxt[0]]
        if run_ok(i, jq, src_of(jq)):
            hi = float(cuts[jq]["st"]) - sum(_cut_dur(cuts[x]) for x in same[pos:nxt[0]])
    if lo is None and nxt and not prev:
        # left side is the scene start: the scene's first dialogue cut begins on the planned opening line
        # (a little lead-in allowed), unless an earlier cut of the scene could have skipped footage
        jq = same[nxt[0]]
        first = same[0]
        if run_ok(first, jq, src_of(jq)):
            t_open = float(lines[0][0])
            # latest start of the first cut: right before the next good cut, minus the cuts in between
            latest_first = float(cuts[jq]["st"]) - sum(_cut_dur(cuts[x]) for x in same[:nxt[0]])
            if latest_first >= t_open - 1.2 - 0.01:
                lo = t_open - 1.2 + sum(_cut_dur(cuts[x]) for x in same[:pos])
                hi_open = latest_first + sum(_cut_dur(cuts[x]) for x in same[:pos])
                hi = hi_open if hi is None else min(hi, hi_open)
    if hi is None and lo is not None and prev and not nxt and len(lines) >= 2 and str((scenes[si] if si is not None and si < len(scenes) else {}).get("end") or "").strip():
        # right side is the planned end of the scene: usable only when the scene's last dialogue cut ends on the
        # planned ending line (then the tail runs on without skipped footage)
        last = same[-1]
        tail = same[prev[0]:]
        after_last = [x for x in range(last + 1, len(cuts)) if cuts[x]["kind"] == "dialogue"
                      and _scene_of_cut(cuts, x, scenes) == si]
        if not after_last and run_ok(same[prev[0]], last, src_of(same[prev[0]])) and pos <= len(same) - 1:
            e_end = float(lines[-1][1])
            end_est = float(cuts[same[prev[0]]]["en"]) + sum(_cut_dur(cuts[x]) for x in tail[1:])
            if abs(end_est - e_end) <= 0.6:
                hi = end_est - sum(_cut_dur(cuts[x]) for x in same[pos:])
            elif end_est < e_end - 0.6 and pos < len(same) - 1:
                hi = (e_end - 0.15) - sum(_cut_dur(cuts[x]) for x in same[pos:len(same) - 1])
    if lo is None or hi is None:
        return None
    if hi < lo - 0.12:
        return None                      # anchors disagree with the cut durations: planned times inconsistent
    return lo, max(lo, hi)


def _first_line_in_cut(lines, t, dur=None, lead=1.0):
    """Index of the first scene subtitle line spoken in a dialogue cut starting at source time t (length dur).
    When dur is given, a cut starting in a pause > lead before a line still speaks that line if the line
    starts inside [t, t + dur - 0.15]. -> index or None."""
    idx = _line_index_at_start(lines, t, lead=lead)
    if idx is not None:
        return idx
    if dur is not None and dur > 0.3:
        nxt = [x for x, r_ in enumerate(lines) if float(r_[0]) > t]
        if nxt:
            x = min(nxt, key=lambda y: float(lines[y][0]))
            if float(lines[x][0]) < t + dur - 0.15:
                return x
    return None


def _same_line_over_window(lines, lo, hi, dur=None):
    """The one scene line spoken at the start of a cut for every source time in [lo, hi], or "" when the window
    touches a pause with no speech or more than one line."""
    if hi < lo:
        hi = lo
    pts = [lo + (hi - lo) * k / 20.0 for k in range(21)]
    for r_ in lines:
        for edge in (float(r_[0]), float(r_[1])):
            if lo < edge < hi:
                pts.append(edge)
    idx = [_first_line_in_cut(lines, t, dur=dur) for t in pts]
    if any(x is None for x in idx) or len(set(idx)) != 1:
        return ""
    # a cue boundary strictly inside the window that sampling could miss
    a_, b_ = float(lines[idx[0]][0]), float(lines[idx[0]][1])
    if hi > b_:
        return ""
    if dur is None and lo < a_ - 1.0:
        return ""
    if dur is not None and lo < a_ - max(1.0, dur - 0.15):
        return ""
    return re.sub(r"\s+", " ", str(lines[idx[0]][2])).strip()


def _is_scene_first_cut(cuts, i, si, scenes):
    same = [j for j in range(len(cuts)) if cuts[j]["kind"] == "dialogue" and _scene_of_cut(cuts, j, scenes) == si]
    return bool(same) and same[0] == i


def _unique_line_idx(lines, text):
    if not lines or not text:
        return None
    hits = [x for x, r_ in enumerate(lines) if _line_sim(str(r_[2]), text) >= 85]
    return hits[0] if len(hits) == 1 else None


def _resolve_uncertain_lines(cuts, spans, scenes, subs_fn, good, caps_txt, out, pend, heard_fn, ai_fn):
    """BiBi Dec 24: an exact-copy cut on credits / intro whose planned line is not certain is settled only by the
    file itself: the cut's own audio (speech recognition) when it still carries the dialogue, else the one scene
    line left between the neighbouring good / confirmed cuts of the same scene. AI (Gemini, then the other keys)
    may pick; an AI pick is used only when the file leaves exactly that one possible line. Otherwise the
    line stays unknown and no guessed line is used."""
    info_ai = {}
    scene_fix = getattr(cuts, "scene_fix", None)
    scene_fix = scene_fix if isinstance(scene_fix, dict) else {}
    cached = {}
    confirmed = {}  # si -> {cut_idx: (line_idx, starts_at_open)}

    def record_confirmed(j, si, lines, line_txt, starts_open):
        k_ = _unique_line_idx(lines, line_txt)
        if k_ is not None:
            confirmed.setdefault(si, {})[j] = (k_, starts_open)

    # seed confirmed anchors from cuts whose own line is explicitly stated in the plan
    for j, c_ in enumerate(cuts):
        if c_["kind"] == "dialogue" and out[j] and out[j].get("src") == "cut" and out[j].get("text"):
            sj = _scene_of_cut(cuts, j, scenes)
            _L, s_lines = _scene_lines_for(cuts, spans, j, sj, scenes, subs_fn, good)
            record_confirmed(j, sj, s_lines, out[j]["text"], True)

    remaining = []
    for i, meta in pend.items():
        L, lines = _scene_lines_for(cuts, spans, i, meta["si"], scenes, subs_fn, good)
        cached[i] = (L, lines)
        heard = ""
        if heard_fn is not None:
            try:
                heard = heard_fn(i) or ""
            except Exception:
                heard = ""
        hl = _heard_line_in(heard, lines)
        if hl:
            out[i].update(text=hl, end_text="", off=0.0, src="whisper", uncertain=False)
            log("PL:wc")
            record_confirmed(i, meta["si"], lines, hl, True)
            continue
        remaining.append(i)

    # fixpoint pass: confirmed cuts narrow brackets for neighbouring pending cuts in the same scene
    while remaining:
        progressed = False
        next_rem = []
        for i in remaining:
            meta = pend[i]
            si = meta["si"]
            L, lines = cached[i]
            has_good_in_scene = any(cuts[j]["kind"] == "dialogue" and good[j]
                                    and _scene_of_cut(cuts, j, scenes) == si for j in range(len(cuts)))
            scene_known = (len(scenes) == 1) or has_good_in_scene or (i in scene_fix)
            cands = _bracket_lines(cuts, spans, i, si, scenes, lines, caps_txt, good, confirmed=confirmed.get(si))
            eff_lines = [] if (meta.get("first") and lines and not scene_known) else lines
            if meta.get("first") and eff_lines:
                op = re.sub(r"\s+", " ", str(eff_lines[0][2])).strip()
                cands = [op] if (not cands or any(_line_sim(c_, op) >= 85 for c_ in cands)) else []
                if cands and _line_sim(op, scenes[si]["start"]) < 70:
                    cands = []
            if len(cands) == 1:
                out[i].update(text=cands[0], end_text="", off=0.0, src="neighbours", uncertain=False)
                log("PL:nb")
                record_confirmed(i, si, eff_lines or lines, cands[0], bool(meta.get("first")))
                progressed = True
                continue
            wl = ""
            try:
                win = _possible_start_window(cuts, spans, i, si, scenes, eff_lines, good)
                if win and eff_lines:
                    wl = _same_line_over_window(eff_lines, *win, dur=_cut_dur(cuts[i]))
            except Exception:
                wl = ""
            if meta.get("first"):
                wl = ""
            elif eff_lines and not meta.get("first") and _is_scene_first_cut(cuts, i, si, scenes) and scene_known:
                op = re.sub(r"\s+", " ", str(eff_lines[0][2])).strip()
                if _line_sim(op, scenes[si]["start"]) >= 70 and not _CREDITISH.search(op):
                    out[i].update(text=op, end_text="", off=0.0, src="scene_start", uncertain=False)
                    log("PL:open")
                    record_confirmed(i, si, eff_lines, op, True)
                    progressed = True
                    continue
            if wl and not _CREDITISH.search(wl) and (not cands or any(_line_sim(c_, wl) >= 85 for c_ in cands)):
                out[i].update(text=wl, end_text="", off=0.0, src="order", uncertain=False)
                log("PL:ord")
                record_confirmed(i, si, eff_lines, wl, False)
                progressed = True
                continue
            meta["cands"] = cands
            meta["lines"] = eff_lines
            next_rem.append(i)
        remaining = next_rem
        if not progressed:
            break
    need_ai = remaining
    if need_ai and ai_fn is not None and scenes:
        try:
            info_ai = ai_fn([(f"C{i}", pend[i]["ask"]) for i in need_ai], scenes) or {}
        except Exception:
            info_ai = {}
    for i in need_ai:
        v = info_ai.get(f"C{i}") or info_ai.get(f"c{i}")
        ok = ""
        if isinstance(v, dict) and str(v.get("line") or "").strip():
            ln = str(v["line"]).strip()
            pool = pend[i].get("cands") or []
            # several possible lines: an AI pick is still a guess, so it is not used
            if len(pool) == 1 and not _CREDITISH.search(ln):
                m_ = [c_ for c_ in pool if _line_sim(c_, ln) >= 85]
                if len(set(m_)) == 1:
                    ok = m_[0]
        if ok:
            out[i].update(text=ok, end_text="", off=0.0, src="ai", uncertain=False)
            log("PL:ai")
        else:
            # nothing in the file confirms which planned line this cut shows: never use a line that may be off
            out[i].update(text="", end_text="", off=0.0, src="unconfirmed", uncertain=True)
            log("PL:unconfirmed")


class _CutList(list):
    pass


def _placed_by_time(cuts, j, scenes):
    for s_ in scenes:
        if s_.get("approx") is not None and abs(float(cuts[j]["st"]) - float(s_["approx"])) <= 240.0:
            return True
    return False


def _fix_scenes_after_scene_end(cuts, spans, scenes, subs_fn, good, caps_txt):
    """A credits / intro cut cannot be placed by its source time, so it takes the scene of the nearest placed cut
    before it. When that previous scene's planned ending line was already spoken by its last good cut, the bad cut
    belongs to the next planned scene instead (scenes follow each other in edit order). -> dict cut -> scene."""
    fix = {}
    if len(scenes) < 2:
        return fix
    base = [_scene_of_cut(cuts, j, scenes) if c["kind"] == "dialogue" else None for j, c in enumerate(cuts)]
    cur = list(base)
    for i, c in enumerate(cuts):
        if c["kind"] != "dialogue" or good[i] or _placed_by_time(cuts, i, scenes) or _cut_own_line(c):
            continue
        prev_d = [j for j in range(i - 1, -1, -1) if cuts[j]["kind"] == "dialogue"]
        if not prev_d:
            continue
        si = cur[prev_d[0]]
        if prev_d[0] in fix and not good[prev_d[0]] and base[i] == base[prev_d[0]]:
            fix[i] = si
            cur[i] = si
            continue
        if si is None or base[i] != si:
            continue
        if si + 1 >= len(scenes):
            continue
        lg = [j for j in range(i) if cuts[j]["kind"] == "dialogue" and good[j] and cur[j] == si]
        if not lg:
            continue
        g = lg[-1]
        try:
            L = subs_fn(spans[g][0]) or []
        except Exception:
            L = []
        a_, b_ = float(cuts[g]["st"]), float(cuts[g]["en"])
        ended = False
        end_t = str(scenes[si].get("end") or "").strip()
        if end_t:
            try:
                for sc_, _x, b2 in sub_cands(L, end_t, None):
                    if sc_ >= 80 and _line_sim(str(L[b2][2]), end_t) >= 75 and abs(float(L[b2][1]) - b_) <= 0.6 and float(L[b2][1]) >= a_ - 0.5:
                        ended = True
            except Exception:
                ended = False
        else:
            # no planned ending line: if the last good cut already reached the end of the scene's subtitle block,
            # no lines remain in scene si so this bad cut belongs to scene si + 1
            try:
                _L2, s_lines = _scene_lines_for(cuts, spans, g, si, scenes, subs_fn, good)
                if s_lines and b_ >= float(s_lines[-1][1]) - 0.6:
                    ended = True
            except Exception:
                ended = False
        if ended:
            cur[i] = si + 1
            fix[i] = si + 1
    # second pass: bad cut(s) before the first good cut of scene 1 when that good cut already starts on scene 1's
    # planned opening line (so the preceding bad cut cannot belong to scene 1 and must belong to scene 0)
    for i, c in enumerate(cuts):
        if c["kind"] != "dialogue" or good[i] or _placed_by_time(cuts, i, scenes) or _cut_own_line(c) or i in fix:
            continue
        if cur[i] != 1:
            continue
        if any(cuts[j]["kind"] == "dialogue" and (good[j] or _placed_by_time(cuts, j, scenes)) for j in range(i)):
            continue
        ng = next((j for j in range(i + 1, len(cuts)) if cuts[j]["kind"] == "dialogue" and good[j] and cur[j] == 1), None)
        if ng is None:
            continue
        starts_open = _line_sim(caps_txt[ng], scenes[1]["start"]) >= 75
        if not starts_open:
            try:
                _L3, ng_lines = _scene_lines_for(cuts, spans, ng, 1, scenes, subs_fn, good)
                if ng_lines and abs(float(cuts[ng]["st"]) - float(ng_lines[0][0])) <= 1.2:
                    starts_open = True
            except Exception:
                pass
        if starts_open:
            cur[i] = 0
            fix[i] = 0
    return fix


def exact_cut_planned_lines(cuts, spans, plan, subs_fn, gemini_fn=None, heard_fn=None):
    """For every exact-copy dialogue cut: the planned dialogue spoken at its start, taken from the plan (the cut's
    own dialogue/lines field, else the planned scene lines) -- never from the cut's own captions when those are not
    the planned dialogue (a cut that landed on credits / an intro).
    -> list (per cut) of {"text", "end_text", "off", "src"} ; montage cuts get None."""
    scenes = plan_dialogue_scenes(plan)
    caps_txt = []
    for sp in spans:
        caps_txt.append(" ".join(str(w) for _a, _b, w in (sp[6] or [])).strip())
    good = []
    for i, c in enumerate(cuts):
        good.append(c["kind"] == "dialogue" and _caps_are_planned(caps_txt[i], scenes, _cut_own_line(c)))
    for j, c_ in enumerate(cuts):
        if c_["kind"] == "dialogue" and not good[j] and caps_txt[j] and not _CREDITISH.search(caps_txt[j]):
            sj = _scene_of_cut(cuts, j, scenes)
            if any(_line_sim(caps_txt[j], str(r_[2])) >= 80
                   for r_ in _scene_lines_for(cuts, spans, j, sj, scenes, subs_fn, good)[1]):
                good[j] = True
    try:
        _cl = _CutList(cuts)
        _cl.scene_fix = _fix_scenes_after_scene_end(_cl, spans, scenes, subs_fn, good, caps_txt)
        cuts = _cl
    except Exception:
        pass
    out, ask, pend = [], [], []
    for i, c in enumerate(cuts):
        if c["kind"] != "dialogue":
            out.append(None); continue
        own = _cut_own_line(c)
        si = _scene_of_cut(cuts, i, scenes)
        sc = scenes[si] if si is not None and si < len(scenes) else None
        info = {"text": "", "end_text": "", "off": 0.0, "src": "", "scene": si}
        if own:
            info.update(text=own, src="cut")
        elif good[i]:
            # the cut's captions are the planned dialogue: they are exactly the words spoken in THIS cut
            info.update(text=caps_txt[i], src="caps")
            if len(info["text"].split()) > 14:
                info["text"] = " ".join(info["text"].split()[:14])
        else:
            # captions are not the dialogue: use the plan
            line, before, after = "", "", ""
            try:
                L = subs_fn(spans[i][0]) or []
            except Exception:
                L = []
            first = next((j for j in range(0, len(cuts)) if cuts[j]["kind"] == "dialogue" and good[j]
                          and _scene_of_cut(cuts, j, scenes) == si), None)
            if first is not None and L and sc:
                # the scene's subtitle lines, anchored on the planned opening line nearest a good cut of this scene
                anchor_t = float(cuts[first]["st"])
                try:
                    hits = sorted(((abs(float(L[a_][0]) - anchor_t), a_) for sc_, a_, _b in sub_cands(L, sc["start"], None) if sc_ >= 80))
                except Exception:
                    hits = []
                if hits and hits[0][0] <= 30.0:
                    a0 = hits[0][1]
                    e0 = len(L) - 1
                    if sc.get("end"):
                        try:
                            eh = sorted(((abs(float(L[b_][1]) - anchor_t), b_) for sc_, _a, b_ in sub_cands(L, sc["end"], None)
                                         if sc_ >= 80 and b_ >= a0 and float(L[b_][0]) - anchor_t < 240.0))
                            if eh:
                                e0 = eh[0][1]
                        except Exception:
                            pass
                    span_lines = L[a0:e0 + 1]
                    # position of this cut inside the scene, in edit seconds from the anchor cut
                    rel_i = float(spans[i][4]) - float(spans[first][4])
                    rel_end = max([float(spans[j][4]) + float(spans[j][3]) for j in range(len(cuts))
                                   if cuts[j]["kind"] == "dialogue" and _scene_of_cut(cuts, j, scenes) == si] or [rel_i + 1.0])
                    rel_end -= float(spans[first][4])
                    s0, s1 = float(L[a0][0]), float(L[e0][1])
                    if span_lines and rel_end > 0.5 and s1 > s0:
                        exp = s0 + max(0.0, rel_i) / rel_end * (s1 - s0)
                        pick_l = min(span_lines, key=lambda r_: abs(float(r_[0]) - exp) if float(r_[1]) >= exp - 0.5 else abs(float(r_[1]) - exp) + 5.0)
                        line = str(pick_l[2])
                        before = " ".join(str(r_[2]) for r_ in span_lines if float(r_[0]) < float(pick_l[0]))
                        after = " ".join(str(r_[2]) for r_ in span_lines if float(r_[0]) > float(pick_l[0]))
            line = re.sub(r"\s+", " ", line).strip()
            if line and not _CREDITISH.search(line):
                info.update(text=line, src="plan_neighbours")
                sure = _confirm_pick_by_source(cuts, spans, i, si, L, span_lines, line)
                if not sure:
                    # position came from edit time (the reference may have skipped gaps): settle it from the file
                    info["uncertain"] = True
                    pend.append((i, {"si": si, "ask": {"pos": i + 1, "before": before[-300:], "after": after[:300],
                                    "caps": caps_txt[i][:200], "guess": line,
                                    "src_near": _subs_near(L, float(c["st"]), float(c["en"]))}}))
            elif sc:
                info.update(text=sc["start"], end_text=sc.get("end") or "", src="plan_scene")
                earlier = [j for j in range(0, i) if cuts[j]["kind"] == "dialogue" and _scene_of_cut(cuts, j, scenes) == si]
                if earlier:
                    # later cut of the scene whose line could not be placed: settle it from the file, never by offset
                    info["uncertain"] = True
                    pend.append((i, {"si": si, "ask": {"pos": i + 1, "before": before[-300:], "after": after[:300],
                                    "caps": caps_txt[i][:200],
                                    "src_near": _subs_near(L, float(c["st"]), float(c["en"]))}}))
                elif _CREDITISH.search(caps_txt[i] or "") or not caps_txt[i]:
                    # first cut of the scene shows credits / intro: the scene opening line is planned, but confirm it
                    info["uncertain"] = True
                    pend.append((i, {"si": si, "first": True, "ask": {"pos": i + 1, "before": "", "after": "",
                                    "caps": caps_txt[i][:200],
                                    "src_near": _subs_near(L, float(c["st"]), float(c["en"]))}}))
            elif caps_txt[i] and not _CREDITISH.search(caps_txt[i]):
                info.update(text=caps_txt[i], src="caps_noplan")
        out.append(info)
    if pend:
        _resolve_uncertain_lines(cuts, spans, scenes, subs_fn, good, caps_txt, out, dict(pend), heard_fn, gemini_fn)
    return out


def retime_captions_for_span(src, st, d, subs, origin, esub=False):
    """Clip-relative caption words for the footage src[st, st+d], timed by that footage's own audio (heard words,
    subtitle words timed by the heard words, forced alignment when clearly supported, onset snap, resync).
    Same rules as the first caption pass: subtitle wording, heard timing; nothing when no word is heard."""
    d = float(d)
    if esub:
        try:
            return esub_caps(subs or [], st, d)
        except Exception:
            return []
    heard = []
    for vad in (True, False):
        try:
            heard = [(a, b, getattr(w_, "raw", "") or str(w_)) for a, b, w_ in src_words(src, st, d, vad=vad) if -0.05 <= a < d - 0.05]
        except Exception:
            heard = []
        if heard:
            break
    caps = list(heard)
    try:
        sc = srt_caps_for_cut(subs, st, d, heard, "repair", origin)
        if sc:
            caps = sc
    except Exception:
        pass
    if caps:
        try:
            txt = " ".join(str(w) for _a, _b, w in caps)
            best = None
            for kind in ("vox", "raw"):
                arr = vocals(src, st, d) if kind == "vox" else pcm(src, st, d)
                aw = forced_align(arr, txt)
                af, am = align_confidence(aw)
                if af >= ALIGN_FRAC_OVERRIDE and am >= ALIGN_MED_OVERRIDE and (best is None or af + am > best[0]):
                    best = (af + am, aw)
                if kind == "vox" and best is not None:
                    break
            if best is not None:
                ac = [(max(0.0, a_), min(d, max(b_, a_ + 0.08)), getattr(w_, "raw", "") or str(w_))
                      for a_, b_, w_, _p in _fix_align_times(best[1]) if -0.05 <= a_ < d - 0.05]
                if ac:
                    caps = ac
        except Exception as e:
            note(stage="repair_align", err=type(e).__name__)
        try:
            caps = snap_onsets(caps, vocals(src, st, d))
        except Exception:
            pass
        try:
            caps = resync(src, st, d, caps)
        except Exception:
            pass
    if not caps:
        return []
    caps = dedupe_consecutive_caps([(max(0.0, float(a)), min(d, float(b)), w) for a, b, w in caps])
    caps = mono(caps, d)
    caps = drop_dangling_tail(caps, d)
    return spoken_caption_words(src, st, d, caps, "repair")


def _span_has_speech(src, st, d, subs=None):
    """True when words are heard in src[st, st+d] (or, failing that, subtitle cues cover it)."""
    for vad in (True, False):
        try:
            if any(-0.05 <= a < float(d) - 0.05 for a, _b, _w in src_words(src, st, d, vad=vad)):
                return True
        except Exception:
            pass
    try:
        return any(float(b) > float(st) + 0.1 and float(a) < float(st) + float(d) - 0.1 for a, b, t in (subs or [])
                   if str(t).strip() and not _CREDITISH.search(str(t)))
    except Exception:
        return False


def captions_follow_speech(src, st, d, caps):
    """True when the caption words sit on the words spoken in src[st, st+d] (independent second pass)."""
    if not caps:
        return False
    try:
        off = _sync_offsets(src, st, d, caps)
    except Exception:
        off = []
    if len(off) >= 2:
        bias = statistics.median(off)
        spread = statistics.median([abs(r_ - bias) for r_ in off])
        return abs(bias) <= 0.35 and spread <= 0.30
    try:
        med, n_ = sync_check(src, st, d, caps)
    except Exception:
        med, n_ = None, 0
    if med is not None and n_:
        return med <= 300
    return True          # nothing measurable: the audio-timed captions are kept


def gemini_retime_captions(src, st, d, caps, subs=None):
    """Gemini looks at the footage strip plus the timed caption lines; when it says the clip should start or end
    slightly earlier / later it gives a shift, which is applied and then checked against the audio. -> caps or None"""
    try:
        import ai_scene_finder as AISF
        if not AISF.keys()["gemini"] or os.environ.get("CUT_QA", "1") == "0":
            return None
        p_ = os.path.join(WORK, "cg_capstrip.jpg")
        strip = extract_shot_strip(src, st, d, p_)
        if not strip:
            return None
        lines = []
        cur = []
        for a, b, w in caps or []:
            if cur and float(a) - cur[-1][1] > 0.6:
                lines.append((cur[0][0], cur[-1][1], " ".join(str(x[2]) for x in cur))); cur = []
            cur.append((float(a), float(b), w))
        if cur:
            lines.append((cur[0][0], cur[-1][1], " ".join(str(x[2]) for x in cur)))
        res = AISF.verify_dialogue_cut_with_gemini([(0, strip), (1, strip)], lines, "", float(d))
    except Exception as e:
        note(stage="repair_caps_gemini", err=type(e).__name__); return None
    finally:
        try: os.remove(os.path.join(WORK, "cg_capstrip.jpg"))
        except Exception: pass
    if not res or not caps:
        return None
    shift = -float(res.get("trim_start_delta") or 0.0)
    if abs(shift) < 0.05:
        return None
    moved = [(max(0.0, float(a) + shift), min(float(d), max(float(b) + shift, float(a) + shift + 0.08)), w) for a, b, w in caps]
    return moved if captions_follow_speech(src, st, d, moved) else None


def repair_captions_for_candidate(src, st, d, subs, origin, esub=False):
    """Captions for a repaired dialogue beat, timed to the NEW footage's speech.
    -> (ok, caps). ok False means the captions could not be timed to the new speech: the repair must not be used."""
    d = float(d)
    caps, err = None, False
    for attempt in range(2):
        try:
            caps = retime_captions_for_span(src, st, d, subs, origin, esub=esub)
            err = False
        except Exception as e:
            note(stage="guard_caption_retime", err=type(e).__name__); caps, err = None, True
        if caps and (esub or captions_follow_speech(src, st, d, caps)):
            return True, caps
        if caps and not esub:
            try:
                fixed = realign_if_drift(src, st, d, caps)[0]
                if fixed and captions_follow_speech(src, st, d, fixed):
                    return True, fixed
            except Exception:
                pass
        if not err and attempt == 0 and caps:
            continue
        if not err:
            break
    if not caps and not err:
        # nothing timed: fine only when nothing is spoken there
        if esub:
            return (not any(float(b) > st + 0.1 and float(a) < st + d - 0.1 for a, b, _t in (subs or []))), []
        return (not _span_has_speech(src, st, d, subs)), []
    if caps and not esub:
        g_ = gemini_retime_captions(src, st, d, caps, subs)
        if g_:
            return True, g_
    return False, None


def swap_beat_words(words, t0, t1, caps, phrase=False):
    """Replace the caption words of the output beat [t0, t1) with new beat-relative caps. -> removed count"""
    t0, t1 = float(t0), float(t1)
    keep = [w for w in words if not (t0 - 0.03 <= float(w["t0"]) < t1 - 0.03)]
    removed = len(words) - len(keep)
    for a, b, w in caps or []:
        if float(a) >= (t1 - t0) - 0.03:
            continue
        keep.append({"t0": t0 + float(a), "t1": t0 + min(float(b), t1 - t0), "word": str(w).upper(), "phrase": bool(phrase)})
    keep.sort(key=lambda w: float(w["t0"]))
    words[:] = keep
    return removed

def exact_cuts_of(plan):
    """Validated 'exact_cuts' list from the plan, or None. Each cut: kind dialogue|montage, start_sec, end_sec (source seconds)."""
    cuts = plan.get("exact_cuts")
    if not isinstance(cuts, list) or not cuts:
        return None
    out = []
    for c in cuts:
        if not isinstance(c, dict): raise RuntimeError("exact cut must be an object")
        a, b = float(c["start_sec"]), float(c["end_sec"])
        if b - a < 0.15: raise RuntimeError("exact cut too short")
        kind = "montage" if str(c.get("kind") or "dialogue") == "montage" else "dialogue"
        out.append({"kind": kind, "source_id": c.get("source_id") or "main", "episode": c.get("episode"), "st": a, "en": b,
                    "own_line": _cut_own_line(c), "caption_text": str(c.get("caption_text") or "").strip()})
    return out


def build_exact(srcs, song, plan, cat_entry, out_path, cuts):
    """Cut exactly the planned source spans in the planned order and lengths: no dialogue search, no trimming,
    no gap tightening, no shot relocation, no 90 s cap. Landscape full frame, hard cuts, no flash/zoom/effects.
    Song plays from 0 s at low background level and rises only for a planned montage."""
    import kw_caps as KW
    QA.clear(); QA.update({"blocks": [], "sync": [], "faces": {}, "layout": {}, "audio": {}, "checks": {}, "exact": True})
    SUB_MODE.clear()
    mode = "zoom_crop" if plan.get("frame_mode") == "zoom_crop" else "letterbox"
    hook_png, hh = make_hook(plan)      # BiBi Dec 20: top hook bar + savage hook on exact-copy edits too
    L = layout_for(mode, bar=hh); bx, by, bw, bh = L["bx"], L["by"], L["bw"], L["bh"]
    QA["layout"] = {"mode": "fullscreen" if mode == "zoom_crop" else "landscape"}
    lang_free = R.is_language_free(plan)
    infos = {}
    for k, p in srcs.items():
        info, w, h = R.probe(p)
        if not (h >= 700 or w >= 1200): log("Q:low"); raise RuntimeError("low res")
        infos[k] = (info, w, h)
        if not lang_free:
            try:
                R.verify_english_audio(p, require_english=True, info=info)
            except R.NoEnglishAudioError:
                if not R.jpn_esub_audio_map(p, info, plan): raise     # BiBi Dec 21: anime Japanese audio + ESUB
                SUB_MODE[p] = "jpn_esub"
    QA["checks"]["audio"] = {"ok": True, "language_free": lang_free, "jpn_esub": sorted(k_ for k_, p_ in srcs.items() if _esub_src(p_))}
    grade = grade_of(plan.get("grade")); sharp = float(plan.get("sharpen") if plan.get("sharpen") is not None else 0.6)

    def key_of(c):
        for cand in (c.get("episode"), c.get("source_id")):
            if cand is not None and str(cand) in srcs: return str(cand)
        return "main" if "main" in srcs else next(iter(srcs))

    xsubs = {}
    def real_subs_x(k):
        """(cues, origin) of a real English subtitle for this source (embedded, saved, or downloaded)."""
        if k not in xsubs:
            cin = CACHE_IN.get(k) or {}
            if _esub_src(srcs[k]) and not (cin.get("subs_origin") == "embedded" and cin.get("src_fp") and cin.get("src_fp") == SRC_FP.get(srcs[k])):
                cin = {}      # Japanese audio: only this exact file's own embedded English track
            if _esub_src(srcs[k]) and not cin.get("subs"):
                L_ = R.get_subs(srcs[k], infos[k][0], plan, k, allow_whisper=False, embedded_stream=True, embedded_only=True)
                if not L_: raise R.NoEnglishAudioError("no english audio and no embedded english subtitles")
                xsubs[k] = (L_, "embedded"); _co(k)["subs"] = [[round(a, 3), round(b, 3), t_] for a, b, t_ in L_]; _co(k)["subs_origin"] = "embedded"
            elif cin.get("subs") and cin.get("subs_origin") in R.REAL_SUB_ORIGINS:
                xsubs[k] = ([(float(a), float(b), str(t_)) for a, b, t_ in cin["subs"]], cin["subs_origin"])
            else:
                try:
                    L_ = R.get_subs(srcs[k], infos[k][0], plan, k, allow_whisper=False)
                    o_ = R.SUB_ORIGIN.get(srcs[k], "none")
                except Exception as e:
                    note(stage="exact_subs", err=type(e).__name__); L_, o_ = [], "none"
                xsubs[k] = (L_, o_)
                if L_ and o_ in R.REAL_SUB_ORIGINS:
                    _co(k)["subs"] = [[round(a, 3), round(b, 3), t_] for a, b, t_ in L_]; _co(k)["subs_origin"] = o_
        return xsubs[k]

    segs, words, shots_tl, faces_tl, spans = [], [], [], [], []
    tpos = 0.0
    for i, c in enumerate(cuts):
        k = key_of(c); src = srcs[k]; d = c["en"] - c["st"]
        p = os.path.join(WORK, f"x{i}.mp4")
        info = box_segment(src, c["st"], d, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"x{i}")
        segs.append(p)
        d_real = real_dur(p, d)
        for sh_ in info:
            shots_tl.append((tpos + sh_["t0"], tpos + sh_["t1"]))
            x, sc, ox, oy = sh_["map"]
            for t, ff in sh_["samples"]:
                faces_tl.append((tpos + t, [((bx + ox + (f[0] - x) * sc) / 2, (by + oy + f[1] * sc) / 2, f[2] * sc / 2, f[3] * sc / 2) for f in ff]))
        caps = []
        if c["kind"] == "dialogue" and _esub_src(src):
            caps = esub_caps(real_subs_x(k)[0], c["st"], d)      # BiBi Dec 21: Japanese audio -> embedded English cues
        elif c["kind"] == "dialogue":
            try: caps = [(a, b, getattr(w_, "raw", "") or str(w_)) for a, b, w_ in src_words(src, c["st"], d) if -0.05 <= a < d - 0.05]
            except Exception as e: note(stage="exact_caps", err=type(e).__name__)
            if not caps:     # quiet voice: listen again without the voice-activity filter
                try: caps = [(a, b, getattr(w_, "raw", "") or str(w_)) for a, b, w_ in src_words(src, c["st"], d, vad=False) if -0.05 <= a < d - 0.05]
                except Exception as e: note(stage="exact_caps_retry", err=type(e).__name__)
            caps = [(max(0.0, a), min(d, max(b, a + 0.08)), w) for a, b, w in caps]
            # BiBi Dec 20: exact subtitle words, timed by the heard words; heard words only when no subtitle exists
            if c.get("caption_text"):
                toks = [w_ for w_ in c["caption_text"].split() if w_]
                if toks:
                    t0_ = caps[0][0] if caps else min(0.15, d * 0.1)
                    t1_ = caps[-1][1] if caps else max(t0_ + 0.2, d - 0.1)
                    t1_ = min(d, max(t1_, t0_ + 0.25))
                    step_ = (t1_ - t0_) / len(toks)
                    caps = [(round(t0_ + j_ * step_, 3), round(t0_ + (j_ + 1) * step_, 3), w_) for j_, w_ in enumerate(toks)]
            else:
                _Lx, _ox = real_subs_x(k)
                _sc = srt_caps_for_cut(_Lx, c["st"], d, caps, i + 1, _ox)
                if _sc: caps = _sc
                caps = spoken_caption_words(src, c["st"], d, caps, i + 1)
        if c["kind"] == "dialogue": caps = drop_dangling_tail(caps, d)
        words += [{"t0": tpos + a, "t1": tpos + b, "word": str(w).upper(), "phrase": bool(_esub_src(src))} for a, b, w in caps]
        spans.append((k, c["st"], d, d_real, tpos, c["kind"], caps))
        QA["blocks"].append({"cut": i + 1, "kind": c["kind"], "src_start": round(c["st"], 2), "src_end": round(c["en"], 2),
                             "dur": round(d_real, 2), "out_start": round(tpos, 2)})
        tpos += d_real
    total = tpos
    tl = os.path.join(WORK, "box_tl.mp4")
    R.assemble(segs, tl); log("C:ok")
    xseg = list(segs)      # kept until the final footage guard has run (it may recut a beat)
    for p in segs: os.remove(p)
    try:
        tl_dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", tl],
                                               text=True, timeout=20).strip())
        if 1.0 < tl_dur < total: total = tl_dur
    except Exception:
        pass

    # ---- dialogue audio (characters' voices), each cut at its exact planned span
    n = int(total * SR) + SR
    dlg = np.zeros((n, 2), np.float32)
    for k, st, d, d_real, at, kind, caps in spans:
        a = np.array(vocals48(srcs[k], st, d), np.float32)
        fr = a[: len(a) // 480 * 480].reshape(-1, 480, 2)
        if len(fr):
            e = np.sqrt((fr ** 2).mean(axis=(1, 2))); act = e[e > 10 ** (-45 / 20)]
            if len(act):
                g = 10 ** (-18 / 20) / float(np.sqrt((act ** 2).mean()))
                a = a * min(g, 0.98 / max(1e-6, float(np.abs(a).max())))
        i0 = int(at * SR); m_ = min(len(a), n - i0, int(d_real * SR) + 480)
        if m_ > 0: dlg[i0:i0 + m_] += a[:m_]
    n = int(total * SR); dlg = dlg[:n]

    # ---- song: continuous from 0 s, low under dialogue, louder on a planned montage
    audio = plan.get("audio") or {}
    song_p = plan.get("song") or {}
    s0 = float(song_p.get("start_sec") or 0)
    mus = song_bed(song, s0, n, SR, 2)   # straight through from the start; never looped
    def _rms(x):
        return float(np.sqrt((x ** 2).mean())) if len(x) else 0.0
    mus_r = _rms(mus) or 1e-6
    dref = 10 ** (-18 / 20)
    low_db = float(audio.get("dialogue_db", -18))
    hi_db = float(audio.get("montage_db", -3))
    g_low = dref * 10 ** (low_db / 20) / mus_r
    g_hi = dref * 10 ** (hi_db / 20) / mus_r
    env = np.full(n, g_low, np.float32)
    mon = [(at, at + d_real) for k, st, d, d_real, at, kind, caps in spans if kind == "montage"]
    rise = int(RISE_SEC * SR)
    for a_, b_ in mon:
        i0, i1 = int(a_ * SR), min(n, int(b_ * SR))
        env[i0:i1] = g_hi
        r0 = max(0, i0 - rise)
        if i0 > r0: env[r0:i0] = np.maximum(env[r0:i0], np.linspace(g_low, g_hi, i0 - r0).astype(np.float32))
        r1 = min(n, i1 + rise)
        if r1 > i1 and i1 < n: env[i1:r1] = np.maximum(env[i1:r1], np.linspace(g_hi, g_low, r1 - i1).astype(np.float32))
    mus *= env[:, None]
    mix = dlg + mus
    wav = os.path.join(WORK, "mix.f32")
    mix.astype(np.float32).tofile(wav)
    afin = loud_chain(wav)
    QA["audio"]["montage_spans"] = [[round(a_, 2), round(b_, 2)] for a_, b_ in mon]

    # ---- captions: small, inside the lower part of the picture, only while someone speaks
    ass = os.path.join(WORK, "caps.ass"); sky = False
    if L["full"]: pt, pb = int(CH * 0.54), int(CH * 0.70)
    else: pt, pb = by + int(bh * 0.55), by + bh
    lay = {"plate_x": 0, "plate_y": pt // 2, "plate_w": bw // 2, "plate_h": (pb - pt) // 2}
    def faces_at(tt):
        best = min(faces_tl, key=lambda z: abs(z[0] - tt), default=(0, []))
        return best[1] if abs(best[0] - tt) < 0.5 else []
    words = drop_repeated_phrases(words)
    lg = logo_spec(L, tl)
    if (plan.get("caption") or {}).get("style", "serif_keyword_glow") == "serif_keyword_glow" and not L["full"]:
        try:
            cap_ = plan.get("caption") or {}
            hl = {w: "#%02X%02X%02X" % _rgb((cap_.get("highlight_colors") or {}).get(str(w).upper(), KW.PALETTE[i % len(KW.PALETTE)]))
                  if (cap_.get("highlight_colors") or {}).get(str(w).upper()) else KW.PALETTE[i % len(KW.PALETTE)]
                  for i, w in enumerate(cap_.get("highlight_words") or [])}
            def faces_px(tt):
                return [(f[0] * 2, f[1] * 2, f[2] * 2, f[3] * 2) for f in faces_at(tt)]
            QA["captions"] = KW.build(words, ass, (bx, by, bw, bh), pr_rows(tl, bh), faces_px, hl, CW, CH, fx=cap_.get("fx") or os.environ.get("CAPTION_FX") or "minimal_pro",
                                     side_clear=(lg or {}).get("clear", 0),
                                     phrase_mode=False)
            sky = True; log("CAP:kw")
        except Exception as e:
            note(stage="kwcaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    if not sky:
        try:
            import sys
            sys.path.insert(0, os.path.join(ROOT, "skycaps"))
            import dialogue_caps as DC
            from pathlib import Path
            import caption_rotation as CRot
            sty = CRot.STYLES.get((plan.get("caption") or {}).get("sky_style") or "P07") or CRot.STYLES["P07"]
            DC.place = _center_place
            sky = bool(DC.build(words, total, lay, faces_at=faces_at, out_ass=Path(ass), shots=shots_tl, style=sty))
            if sky: _recolor(ass, plan.get("caption") or {})
        except Exception as e:
            note(stage="skycaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    if not sky:
        R.make_ass([(w["t0"], w["t1"], w["word"]) for w in words], "", [], "glow", bh, ass, False); log("CAP:fb")

    def _xrebuild_caps_after_repair():
        words[:] = drop_repeated_phrases(words)
        if sky and os.path.exists(ass):
            os.remove(ass)
        try:
            if (plan.get("caption") or {}).get("style", "serif_keyword_glow") == "serif_keyword_glow" and not L["full"]:
                KW.build(words, ass, (bx, by, bw, bh), pr_rows(tl, bh), faces_px, hl, CW, CH, fx=cap_.get("fx") or os.environ.get("CAPTION_FX") or "minimal_pro",
                         side_clear=(lg or {}).get("clear", 0), phrase_mode=False)
                return
        except Exception as e:
            note(stage="kwcaps_repair", err=type(e).__name__)
        try:
            import sys
            sys.path.insert(0, os.path.join(ROOT, "skycaps"))
            import dialogue_caps as DC
            from pathlib import Path
            import caption_rotation as CRot
            sty = CRot.STYLES.get((plan.get("caption") or {}).get("sky_style") or "P07") or CRot.STYLES["P07"]
            DC.place = _center_place
            if DC.build(words, total, lay, faces_at=faces_at, out_ass=Path(ass), shots=shots_tl, style=sty):
                _recolor(ass, plan.get("caption") or {}); return
        except Exception as e:
            note(stage="skycaps_repair", err=type(e).__name__)
        R.make_ass([(w["t0"], w["t1"], w["word"]) for w in words], "", [], "glow", bh, ass, False)
    _XCAP["fn"] = _xrebuild_caps_after_repair

    bg = (f"[v2]scale=540:960:force_original_aspect_ratio=increase,crop=540:960,boxblur=24:3,eq=brightness=-0.14:saturation=0.80:contrast=0.95,scale={CW}:{CH},setsar=1[bg];"
          if bg_mode(plan) == "blur" else f"[v2]scale={CW}:{CH},setsar=1,drawbox=c=black:t=fill[bg];")
    ov_in, ov_f, ov_out = overlay_chain(L, hook_png, hh, lg)
    fc = ("[0:v]split=2[bx0][v2];[bx0]null[box];" + bg + f"[bg][box]overlay={bx}:{by}[c2];" +
          ov_f + f"[{ov_out}]ass={ass}:fontsdir=skycaps/remotion/public/fonts,setsar=1,setdar=9/16,fps={FPS},format=yuv420p[vout];"
          f"[1:a]{afin}[aout]")
    def _xrender_final():
        run(["ffmpeg", "-y", "-v", "error", "-i", tl, "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", wav, *ov_in,
             "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-aspect", "9:16", "-shortest", "-t", f"{total:.3f}",
             "-c:v", "libx264", "-preset", "faster", "-threads", "0", "-profile:v", "high", "-level", "5.2", "-b:v", "35M", "-maxrate", "40M", "-bufsize", "70M",
             "-g", "120", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", out_path])
    _xrender_final()
    log("X:exact")
    # ---- final credits / intro / logo / trailer guard on reference-copy edits too (BiBi Dec 24)
    xd_beats, xm_beats = [], []
    try:
        import ai_scene_finder as _AISF_PL
        _kk = _AISF_PL.keys()
        _gpl = _AISF_PL.identify_planned_lines if any(_kk.values()) else None
    except Exception:
        _gpl = None
    _cuts_pl = [dict(c_, own_line=c_.get("own_line") or "") for c_ in cuts]

    def _xheard(i_):
        """What the file's own audio says in exact cut i_ (speech recognition on the vocals), "" when unknown."""
        k_, st_, d_ = spans[i_][0], float(spans[i_][1]), float(spans[i_][2])
        if _esub_src(srcs[k_]):
            return ""
        for vad_ in (True, False):
            try:
                ws_ = [str(getattr(w_, "raw", "") or w_) for a_, _b, w_ in src_words(srcs[k_], st_, d_, vad=vad_) if -0.05 <= a_ < d_]
            except Exception:
                ws_ = []
            if ws_:
                return " ".join(ws_)
        return ""
    try:
        xplanned = exact_cut_planned_lines(_cuts_pl, spans, plan, lambda k_: real_subs_x(k_)[0], gemini_fn=_gpl,
                                           heard_fn=_xheard)
    except Exception as e:
        note(stage="exact_planned_lines", err=type(e).__name__); xplanned = [None] * len(spans)
    for xi_, (k_, st_, d_, dr_, at_, kind_, caps_) in enumerate(spans):
        b_ = {"path": xseg[xi_], "k": k_, "t0": at_, "t1": at_ + dr_, "dur": dr_, "seg_idx": xi_, "grade": grade}
        if kind_ == "dialogue":
            txt_ = " ".join(str(w_) for _a, _b, w_ in (caps_ or [])).strip()
            pl_ = xplanned[xi_] if xi_ < len(xplanned) else None
            pl_unc = bool(pl_ and (pl_.get("uncertain") or pl_.get("src") == "unconfirmed"))
            b_.update({"src_t": float(st_), "text": "" if pl_unc else ((pl_ or {}).get("text") or txt_),
                       "end_text": "" if pl_unc else ((pl_ or {}).get("end_text") or ""),
                       "piece_off": float((pl_ or {}).get("off") or 0.0), "planned_src": (pl_ or {}).get("src") or "caps"})
            xd_beats.append(b_)
        else:
            b_.update({"t": float(st_), "d": float(d_), "j": xi_})
            xm_beats.append(b_)

    def _xsrc_len(src):
        try: return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", src], text=True, timeout=20).strip())
        except Exception: return 3600.0
    xkind = str(plan.get("kind") or plan.get("content_type") or "movie")
    def _xsafe(k):
        try: dur_k = float(infos[k][0].get("format", {}).get("duration") or 0) or _xsrc_len(srcs[k])
        except Exception: dur_k = _xsrc_len(srcs[k])
        if xkind == "movie" and dur_k > 1800: return 90.0, min(dur_k - 420.0, dur_k * 0.88)
        if dur_k > 900:
            if xkind in ("anime", "series", "cartoon"): return min(120.0, dur_k * 0.08), dur_k * 0.84
            return min(150.0, dur_k * 0.1), dur_k * 0.84
        return 0.0, dur_k * 0.88
    xused = [(k_, float(st_), float(st_) + float(d_)) for k_, st_, d_, _dr, _at, _kd, _c in spans]

    def _xgain(a):
        fr = a[: len(a) // 480 * 480].reshape(-1, 480, 2)
        if len(fr):
            e = np.sqrt((fr ** 2).mean(axis=(1, 2))); act = e[e > 10 ** (-45 / 20)]
            if len(act):
                g = 10 ** (-18 / 20) / float(np.sqrt((act ** 2).mean()))
                a = a * min(g, 0.98 / max(1e-6, float(np.abs(a).max())))
        return a

    def _xrecut_montage(mb, nk, nt):
        box_segment(srcs[nk], nt, mb["d"], infos[nk][1], infos[nk][2], mode, "auto_face", L, grade, sharp, mb["path"], "xg%d" % mb["j"])
        mb["k"] = nk; mb["t"] = float(nt)

    _XCAP = {}

    def _xrecut_dialogue(db, nk, nt):
        nonlocal afin
        dur_ = float(db["dur"])
        box_segment(srcs[nk], nt, dur_, infos[nk][1], infos[nk][2], mode, "auto_face", L, grade, sharp, db["path"], "xd%d" % db["seg_idx"])
        a = _xgain(np.array(vocals48(srcs[nk], nt, dur_), np.float32))
        i0 = int(float(db["t0"]) * SR); i1 = min(len(dlg), i0 + int(round(dur_ * SR)), i0 + len(a))
        if i1 > i0:
            dlg[i0:i1] = a[: i1 - i0]
        (dlg[:n] + mus).astype(np.float32).tofile(wav)
        afin = loud_chain(wav)
        db["k"] = nk; db["src_t"] = float(nt)
        caps_ = db.pop("_repair_caps", None)
        if caps_ is None:
            Lx_, ox_ = real_subs_x(nk)
            ok_, caps_ = repair_captions_for_candidate(srcs[nk], nt, dur_, Lx_, ox_, esub=_esub_src(srcs[nk]))
            if not ok_:
                raise _RepairCapsFailed()
        try:
            swap_beat_words(words, db["t0"], db["t1"], caps_, phrase=_esub_src(srcs[nk]))
            if _XCAP.get("fn"):
                _XCAP["fn"]()
            QA.setdefault("credits_guard_caps", []).append({"beat": round(float(db["t0"]), 2), "words": len(caps_)})
            log("CG:xdcap")
        except Exception as e:
            note(stage="guard_caption_retime", err=type(e).__name__)
            raise _RepairCapsFailed() from e

    def _xaudio_ok(k, t, db):
        text = str(db.get("_probe_text") or db.get("text") or "").strip()
        if not text:
            return False
        Lx_, _ox = real_subs_x(k)
        if _esub_src(srcs[k]):
            m_ = esub_match_block(Lx_, text, None, t + 0.3, [0.08, 0.15], 6)
        else:
            m_ = match_block(srcs[k], Lx_, text, None, t + 0.3, [0.08, 0.15], 6)
        return bool(m_.get("st") is not None and (m_.get("verified") or m_.get("unverified")) and abs(float(m_["st"]) - t) < 4.0)

    def _xvision_ok(k, t, d):
        import ai_scene_finder as AISF
        if not AISF.keys()["gemini"] or os.environ.get("VISION_VET", "1") == "0":
            return None
        p_ = os.path.join(WORK, "cg_xcand.jpg")
        try:
            r_ = extract_shot_strip(srcs[k], t, d, p_)
            if not r_:
                return None
            v_ = (AISF.classify_footage_with_vision([("R0", r_)]) or {}).get("R0")
            return None if v_ is None else (not v_["bad"])
        finally:
            try: os.remove(p_)
            except Exception: pass

    def _xpiece_line(db):
        if db.get("planned_src") in ("caps", "cut", "plan_neighbours", "gemini", "whisper", "neighbours", "scene_start", "order", "ai", "unconfirmed"):
            return ""          # text already names the line spoken at this cut's start
        return piece_line_of(db, plan_dialogue_scenes(plan))

    def _xdialogue_caps_for(db, nk, nt, dur_):
        Lx_, ox_ = real_subs_x(nk)
        return repair_captions_for_candidate(srcs[nk], nt, dur_, Lx_, ox_, esub=_esub_src(srcs[nk]))

    def _xfind_dialogue(db, dur_):
        return find_clean_dialogue_footage(db, srcs, lambda k_: real_subs_x(k_)[0], xused, dur_,
                                           audio_check=_xaudio_ok, vision_ok=_xvision_ok, piece_line_fn=_xpiece_line,
                                           many=True, beats=xd_beats)

    try:
        guard_final_footage(out_path, plan, srcs, xd_beats, xm_beats, None, xused, _xsafe, _xsrc_len, L.get("box"),
                            _xrecut_montage, lambda: (R.assemble(xseg, tl), _xrender_final()),
                            dlg_recut_fn=_xrecut_dialogue, dlg_find_fn=_xfind_dialogue, spot_vision_ok=_xvision_ok,
                            dlg_caps_fn=_xdialogue_caps_for)
    except RuntimeError:
        raise
    except Exception as e:
        log(f"CG:x:{type(e).__name__}")
        raise RuntimeError("credits/intro/trailer footage remains: footage check could not finish") from e
    finally:
        for p_ in [tl, wav] + xseg:
            try:
                if os.path.exists(p_): os.remove(p_)
            except Exception:
                pass
    qa_frames(out_path, total, L)
    if plan.get("_song_fallback"): QA["song"] = "fallback"
    note(stage="qa", **QA)
    note(stage="render", total=round(total, 2), exact_cuts=len(cuts))
    return total


def pr_rows(tl, bh):
    import kw_caps as KW
    return KW.pic_rows(tl, bh)


def loud_chain(wav):
    """two-pass loudnorm (EBU R128) -> -14 LUFS integrated, -1 dBTP, linear gain when possible; safe single-pass fallback"""
    base = "loudnorm=I=-14:TP=-1:LRA=11"
    tail = ",aresample=48000,alimiter=limit=0.89:attack=3:release=60:level=false"
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", wav,
                            "-af", base + ":print_format=json", "-f", "null", "-"], capture_output=True, text=True, timeout=300)
        j = json.loads(r.stderr[r.stderr.rfind("{"):r.stderr.rfind("}") + 1])
        mi, mtp, mlra, mth, off = (float(j[x]) for x in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset"))
        if not all(np.isfinite([mi, mtp, mlra, mth, off])) or mi < -70: raise ValueError("silent")
        QA["audio"]["loudness_in_lufs"] = round(mi, 1); log("LN:2p")
        return (f"{base}:measured_I={mi:.2f}:measured_TP={mtp:.2f}:measured_LRA={mlra:.2f}:measured_thresh={mth:.2f}"
                f":offset={off:.2f}:linear=true" + tail)
    except Exception:
        log("LN:1p"); return base + tail

def qa_frames(path, total, L):
    """visual QA: faces touching the box edges on frames every 2 s + contact sheet"""
    try:
        import cv2
        bw, bh, bx, by = L["bw"], L["bh"], L["bx"], L["by"]
        cut = 0; seen = 0; t = 1.0; hook_ov = 0
        while t < total:
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1", "-vf",
                                  f"crop={bw}:{bh}:{bx}:{by},scale={bw // 2}:{bh // 2}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                                 capture_output=True).stdout
            w2, h2 = bw // 2, bh // 2
            if len(raw) >= w2 * h2 * 3:
                img = np.frombuffer(raw[:w2 * h2 * 3], np.uint8).reshape(h2, w2, 3)
                for x, y, w, h in detect(img):
                    seen += 1
                    if x < 3 or x + w > w2 - 3: cut += 1
                    hk = QA["layout"].get("hook")
                    if hk and L.get("full") and not (y + h < (hk[1] - by) / 2 or y > (hk[1] - by + hk[3]) / 2 or x + w < 0 or x > w2): hook_ov += 1
            t += 2.0
        QA["faces"]["visual"] = {"faces_seen": seen, "touching_frame_edge": cut, "faces_under_hook_box": hook_ov}
        n = int(total // 2) + 1; rows = (n + 5) // 6
        run(["ffmpeg", "-y", "-v", "error", "-i", path, "-vf", f"fps=0.5,scale=360:640,tile=6x{rows}", "-frames:v", "1", "contact.png"])
    except Exception as e:
        note(stage="qa_frames", err=f"{type(e).__name__}: {str(e)[:200]}")
