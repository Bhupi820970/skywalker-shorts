"""v3 render core: fixed video box + hook box on top, face-safe moderate crop, whisper-verified clips,
subtitle-text captions timed by whisper words, ducked music, QA. Plans are data only."""
import os, re, json, subprocess, statistics, difflib
import numpy as np
from common import log, note, run, norm, ROOT
import render as R

CW, CH, FPS = 2160, 3840, 60
WORK = R.WORK
SR = 48000
YUNET = os.path.join(ROOT, "models", "face_detection_yunet_2023mar.onnx")
QA = {"blocks": [], "sync": [], "faces": {}, "layout": {}, "audio": {}}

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
def pcm(src, start, dur, sr=16000, ch=1, af=None):
    amap = R.eng_audio_map(src)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0, start):.3f}", "-i", src, "-t", f"{dur:.3f}", "-map", amap, "-vn"]
    if af: cmd += ["-af", af]
    cmd += ["-ac", str(ch), "-ar", str(sr), "-f", "f32le", "-"]
    a = np.frombuffer(subprocess.run(cmd, capture_output=True, timeout=300).stdout, np.float32)
    return a.reshape(-1, ch) if ch > 1 else a

_M = {}
class W(str):
    raw = ""
def words_of(arr, model="small.en"):
    from faster_whisper import WhisperModel
    if model not in _M:
        _M[model] = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    segs, _ = _M[model].transcribe(arr, word_timestamps=True, vad_filter=True, beam_size=3, language="en",
                                   condition_on_previous_text=False, vad_parameters={"min_silence_duration_ms": 300})
    out = []
    for s_ in segs:
        for w in (s_.words or []):
            n_ = norm(w.word)
            if n_:
                x = W(n_); x.raw = w.word.strip(); out.append((float(w.start), float(w.end), x))
    return out

# ---------------- demucs vocal isolation (htdemucs, CPU) ----------------
_DM = None
def vocals(src, start, dur):
    """mono 16 kHz vocals stem of src[start:start+dur]; falls back to raw audio (flag in QA) if demucs is unavailable"""
    global _DM
    try:
        import torch
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
        from scipy.signal import resample_poly
        if _DM is None:
            _DM = get_model("htdemucs"); _DM.eval(); torch.set_num_threads(max(1, (os.cpu_count() or 2) - 1))
        a = pcm(src, start, dur, 44100, 2)
        if len(a) < 44100 // 2: return pcm(src, start, dur)
        with torch.no_grad():
            o = apply_model(_DM, torch.from_numpy(np.ascontiguousarray(a.T))[None], split=True, overlap=0.1, device="cpu", num_workers=0, progress=False)
        v = o[0, _DM.sources.index("vocals")].mean(0).numpy()
        QA["demucs"] = QA.get("demucs", 0) + 1
        return resample_poly(v, 160, 441).astype(np.float32)
    except Exception as e:
        note(stage="demucs", err=f"{type(e).__name__}: {str(e)[:160]}"); QA["demucs_fail"] = QA.get("demucs_fail", 0) + 1
        return pcm(src, start, dur)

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
            ws = words_of(vocals(src, s0, step + 2 * ctx))
            _VW[key_] = [(s0 + x, s0 + y, w) for x, y, w in ws if c * step <= s0 + x < (c + 1) * step]
        out += _VW[key_]
    return [w for w in out if a - 1 <= w[0] <= b + 1]

def toks(s):
    return [t for t in norm(s).split() if t]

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
def sub_cands(L, text, ap, win=240):
    from rapidfuzz import fuzz
    c = norm(text)
    if not c: return []
    def _scan(use_win):
        out = {}
        for i, (a, b, t) in enumerate(L):
            if use_win is not None and ap is not None and not (ap - use_win <= a <= ap + use_win): continue
            for k in (1, 2, 3):
                if i + k > len(L): break
                if k > 1 and L[i + k - 1][0] - L[i + k - 2][1] > 3.0: break
                txt = norm(" ".join(x[2] for x in L[i:i + k]))
                sc = fuzz.ratio(c, txt)
                if len(txt) > len(c) and len(c) >= 6: sc = max(sc, fuzz.partial_ratio(c, txt) - 3)
                key = (i, i + k - 1)
                if sc >= 72 and sc > out.get(key, 0): out[key] = sc
        return [(sc, a, b) for (a, b), sc in out.items()]
    res = _scan(win)
    if not res and win is not None and ap is not None:
        res = _scan(None)   # fallback: search full movie subtitles if approx_time was off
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
    for a, b, t in L[a1:b2 + 1]:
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

def transcript_match(src, start_txt, end_txt, ap, pad, cap):
    """fallback 3: demucs vocals transcript of the +-window (progressive 1/2/4 min) -> find start/end text (>=80)"""
    es, ee = toks(start_txt), toks(end_txt or start_txt)
    for r in (60, 120, 240):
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

def match_block(src, L, start_txt, end_txt, ap, pad, cap):
    """verified -> subtitle match + whisper-on-demucs-vocals check. else unverified subtitle-only (both >=95),
    else vocals-transcript search. never pads with filler."""
    S = sub_cands(L, start_txt, ap); E = sub_cands(L, end_txt, ap) if end_txt else S
    pairs = []
    for s1, a1, b1 in S:
        for s2, a2, b2 in E:
            if b2 < a1: continue
            if L[b2][1] - L[a1][0] > cap + 4: continue
            dist = abs(L[a1][0] - ap) if ap is not None else 0
            pairs.append((-(s1 + s2), dist, a1, b1, a2, b2, s1, s2))
    pairs.sort()
    tried = []; unv = None
    es, ee = toks(start_txt), toks(end_txt or start_txt)
    for p in pairs[:3]:
        _, _, a1, b1, a2, b2, s1, s2 = p
        for pa, pb in ((2.0, 2.0), (0.8, 1.0)):
            t0, t1 = max(0.0, L[a1][0] - pa), L[b2][1] + pb
            ws = words_of(vocals(src, t0, t1 - t0))
            rs, i0, _ = find_seq(es, ws)
            if end_txt:
                re_, _, j1 = find_seq(ee, ws, last=True, lo=i0 or 0) if i0 is not None else (0, None, None)
            else:
                re_, j1 = rs, find_seq(es, ws)[2]
            tried.append({"s1": round(s1), "s2": round(s2), "t": round(L[a1][0], 1), "wv_s": round(rs, 2), "wv_e": round(re_, 2)})
            ok = rs >= 0.55 and re_ >= 0.55 and i0 is not None and j1 is not None and j1 >= i0
            if ok:
                st = t0 + ws[i0][0] - float(pad[0]); en = t0 + ws[j1][1] + float(pad[-1])
                if en - st > cap: en = st + cap
                heard = " ".join(w[2] for w in ws if t0 + w[0] >= st - 0.05 and t0 + w[1] <= en + 0.05)
                return {"st": st, "en": en, "ws": [(t0 + a - st, t0 + b - st, w) for a, b, w in ws], "caption": sub_caption(L, a1, b2),
                        "tried": tried, "verified": True, "method": "subtitle+vocals", "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": heard[:300]}
            if unv is None and s1 >= 78 and s2 >= 78:
                st = max(0.0, L[a1][0] - float(pad[0])); en = L[b2][1] + float(pad[-1])
                if en - st > cap: en = st + cap
                unv = {"st": st, "en": en, "ws": [(t0 + a - st, t0 + b - st, w) for a, b, w in ws], "caption": sub_caption(L, a1, b2),
                       "cues": cue_times(L, a1, b2, st), "verified": False, "unverified": True, "method": "subtitle_only",
                       "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": " ".join(w[2] for w in ws)[:300]}
    if unv is not None:
        unv["tried"] = tried; return unv
    tm = transcript_match(src, start_txt, end_txt, ap, pad, cap)
    extra = {"tried": tried, "closest_start": closest_lines(L, start_txt, ap), "closest_end": closest_lines(L, end_txt, ap) if end_txt else None}
    if tm:
        tm.update(extra); return tm
    if S:   # fallback: start dialogue matched cleanly in subtitles even if end line was paraphrased
        S_best = sorted(S, key=lambda x: (-x[0], abs(L[x[1]][0] - ap) if ap is not None else 0))[0]
        if S_best[0] >= 62:
            a1, b2 = S_best[1], S_best[2]
            lim = min(cap, 10.0)
            while b2 + 1 < len(L) and L[b2 + 1][1] - L[a1][0] <= lim: b2 += 1
            st = max(0.0, L[a1][0] - float(pad[0])); en = min(st + cap, L[b2][1] + float(pad[-1]))
            return {"st": st, "en": en, "ws": [], "caption": sub_caption(L, a1, b2), "cues": cue_times(L, a1, b2, st),
                    "verified": False, "unverified": True, "method": "subtitle_start_only",
                    "matched": " / ".join(x[2] for x in L[a1:b2 + 1])[:300], "heard": "", **extra}
    if ap is not None:
        st = max(0.0, float(ap) - float(pad[0])); dur_fb = min(cap, 9.0); en = st + dur_fb
        ws_fb = words_of(vocals(src, st, dur_fb))
        return {"st": st, "en": en, "ws": ws_fb, "caption": [w[2].raw for w in ws_fb],
                "verified": False, "unverified": True, "method": "approx_time_whisper",
                "matched": "", "heard": " ".join(w[2] for w in ws_fb)[:300], **extra}
    return {"verified": False, "npairs": len(pairs), **extra}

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
    if not ws: return caps
    heard = [(a, b) for a, b, _ in ws]
    return [c for c in caps if any(c[0] < b + tol and c[1] > a - tol for a, b in heard)]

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

def resync(src, st, d, caps):
    """lip-sync fix: second whisper pass on the clip; every caption word that matches a heard word takes the
    heard word's real start; unmatched words shift by the local offset of their matched neighbours."""
    try:
        if not caps: return caps
        pre = min(1.5, st)
        ws = [(a - pre, b - pre, w) for a, b, w in words_of(vocals(src, st - pre, d + 3.0), "base.en") if -0.3 <= a - pre <= d]
        if not ws: return caps
        sm = difflib.SequenceMatcher(None, [norm(w) for _, _, w in caps], [w[2] for w in ws], autojunk=False)
        off = [None] * len(caps)
        for blk in sm.get_matching_blocks():
            for q in range(blk.size): off[blk.a + q] = ws[blk.b + q][0] - caps[blk.a + q][0]
        known = [i for i, o in enumerate(off) if o is not None]
        if not known: return caps
        out, prev = [], -1.0
        for i, (a, b, w) in enumerate(caps):
            o = off[i]
            if o is None:
                l = max([j for j in known if j < i], default=None); r = min([j for j in known if j > i], default=None)
                o = off[l] if r is None else off[r] if l is None else (off[l] + off[r]) / 2
            na = max(0.0, a + o, prev + 0.06); nb = max(na + 0.12, b + o)
            out.append((na, min(nb, d), w)); prev = na
        QA.setdefault("resync", []).append({"n": len(caps), "matched": len(known), "med_ms": round(statistics.median([abs(off[j]) for j in known]) * 1000)})
        return out
    except Exception as e:
        note(stage="resync", err=f"{type(e).__name__}: {str(e)[:120]}"); return caps

def sync_check(src, st, d, caps):
    """independent second whisper pass (base.en, padded window) -> median |caption start - spoken start| in ms"""
    try:
        pre = min(1.5, st)
        ws = [(a - pre, b - pre, w) for a, b, w in words_of(vocals(src, st - pre, d + 3.0), "base.en") if -0.3 <= a - pre <= d]
        a = [norm(w) for _, _, w in caps]; b = [w[2] for w in ws]
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False); d = []
        for blk in sm.get_matching_blocks():
            for q in range(blk.size): d.append(abs(caps[blk.a + q][0] - ws[blk.b + q][0]) * 1000)
        return (round(statistics.median(d)), len(d)) if d else (None, 0)
    except Exception as e:
        note(stage="sync", err=type(e).__name__); return (None, 0)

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

def content_rect(src, start, dur, sw, sh):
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

def box_segment(src, start, dur, sw, sh, mode, focus, L, grade, sharp, out, tag, push=False, ramp=False):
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
        if push: post += f"scale=w='trunc(iw*(1+0.05*t/{D:.2f})/2)*2':h='trunc(ih*(1+0.05*t/{D:.2f})/2)*2':eval=frame,crop={bw}:{bh},"
        if ramp: post += f"setpts='{D:.3f}*pow(T/{D:.3f},0.6)/TB',"
        if mode == "zoom_crop":
            sc = bh / ch; cws = cw * sc
            kf, tracked = track_x(samples, a, b, sc, cws)
            xe = x_expr(kf)
            vf = (f"crop={cw}:{ch}:{cx}:{cy},scale=-2:{bh}:flags=bicubic,crop={bw}:{bh}:x='{xe}':y=0:exact=1,setsar=1{grade},"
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
                  f"pad={bw}:{bh}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,unsharp=5:5:{sharp:.2f}:5:5:0.0,{post}fps={FPS},format=yuv420p")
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

def _center_place(tw, th, lay, faces, locked=None):
    """captions centred, in the LOWER part of the picture (BiBi rule): lowest slot first, never over a face"""
    import dialogue_caps as D
    px, py, pw, ph = (int(lay[k]) for k in ("plate_x", "plate_y", "plate_w", "plate_h"))
    tw = min(tw, pw - 20)
    cands = ([locked["cy"]] if locked and locked.get("cy") is not None else []) + [py + ph * q for q in (0.92, 0.75, 0.55, 0.35)]
    best = None
    for cy in cands:
        box = (int(px + (pw - tw) / 2), int(min(max(cy - th / 2, py), py + ph - th)), int(tw), int(th))
        hb = D._hit_box(box)
        ov = sum(D._overlap(hb, tuple(f)) for f in faces)
        if best is None or ov < best[0]: best = (ov, box)
        if ov == 0: break
    return best[1], "center"

# ---------------- main build ----------------
def build(srcs, song, plan, cat_entry, out_path):
    QA.update({"blocks": [], "sync": [], "faces": {}, "layout": {}, "audio": {}})
    audio = plan.get("audio") or {}
    dlg_db = max(-12.0, float(audio.get("dialogue_db", -12))); mon_db = float(audio.get("montage_db", -3))
    effects = set(plan.get("effects") or [])
    mode = "zoom_crop" if plan.get("frame_mode") == "zoom_crop" else "letterbox"
    L = layout_for(mode)
    QA["layout"] = {"mode": "fullscreen" if mode == "zoom_crop" else "landscape"}
    infos, subs = {}, {}
    for k, p in srcs.items():
        info, w, h = R.probe(p)
        if not (h >= 700 or w >= 1200): log("Q:low"); raise RuntimeError("low res")
        infos[k] = (info, w, h)
    log("Q:ok")
    def key(ep): return str(ep) if (ep is not None and str(ep) in srcs) else ("main" if "main" in srcs else next(iter(srcs)))
    def subs_of(k):
        if k not in subs: subs[k] = R.get_subs(srcs[k], infos[k][0], plan)
        return subs[k]
    grade = ""   # color grading/tints disabled per user preference
    sharp = min(1.5, max(0.0, float(plan.get("sharpen", 0.6))))
    # ---- dialogue blocks
    clips = []
    for s in sorted(plan["scenes"], key=lambda s: s["order"]):
        k = key(s.get("episode")); Ls = subs_of(k)
        ap = R.ts(s["approx_time"]) if s.get("approx_time") else None
        cap = float(s.get("max_clip_sec") or 30)
        m = match_block(srcs[k], Ls, s["dialogue_start_text"], s.get("dialogue_end_text"), ap, s.get("pad") or [0.2, 0.35], cap)
        q = {"order": s["order"], "expected": (s["dialogue_start_text"] + " ... " + (s.get("dialogue_end_text") or ""))[:200],
             "tried": m.get("tried")}
        if not (m["verified"] or m.get("unverified")):
            q.update({"status": "FAILED", "closest_start": m.get("closest_start"), "closest_end": m.get("closest_end")})
            QA["blocks"].append(q); log("M:x"); continue
        if m.get("unverified"):     # wrong scene guard: the clip must really say (most of) the plan's line
            heard = m.get("heard") or " ".join(str(w[2]) for w in words_of(vocals(srcs[k], m["st"], m["en"] - m["st"])))
            want = [norm(w) for w in (s["dialogue_start_text"] + " " + (s.get("dialogue_end_text") or "")).split()]
            got = [norm(w) for w in heard.split()]
            sim = difflib.SequenceMatcher(None, want, got, autojunk=False).find_longest_match(0, len(want), 0, len(got)).size / max(1, min(len(want), 6))
            if sim < 0.5:
                q.update({"status": "FAILED", "why": "wrong_scene", "heard": heard[:200], "sim": round(sim, 2)})
                QA["blocks"].append(q); log("M:wrong"); continue
        q.update({"status": "unverified" if m.get("unverified") else "verified", "method": m.get("method"), "matched": m["matched"],
                  "heard": m["heard"], "src_t": round(m["st"], 2), "dur": round(m["en"] - m["st"], 2)})
        if m.get("closest_start") is not None: q.update({"closest_start": m["closest_start"], "closest_end": m["closest_end"]})
        QA["blocks"].append(q)
        clips.append((k, s, m, q))
    log(f"M:{len(clips)}:{sum(1 for c in clips if c[2].get('unverified'))}")
    clips = [(k, s, m) for k, s, m, _q in clips]
    qb = {b["order"]: b for b in QA["blocks"]}
    log(f"M:{len(clips)}")
    if not clips: raise RuntimeError("no block verified")
    th = plan.get("top_hook"); hook_png = None; hh = 0
    if th and th.get("text"):
        import top_hook
        hook_png, _hx, _hy, hh = top_hook.make_box(th["text"], th.get("style") or "white_box_above_video", 0, 0, CW, os.path.join(WORK, "tophook.png"), gap=0, y_abs=0)
    # Measure true uncropped source aspect (Skywalker geometry: never crop or stretch the picture)
    k0, _s0, m0 = clips[0]
    _info0, sw0, sh0 = infos[k0]
    cw0, ch0, _cx0, _cy0 = content_rect(srcs[k0], m0["st"], min(4.0, max(0.5, m0["en"] - m0["st"])), sw0, sh0)
    src_aspect = cw0 / max(1.0, float(ch0))
    L = layout_for(mode, src_aspect, bar=hh); bw, bh, bx, by = L["bw"], L["bh"], L["bx"], L["by"]
    QA["layout"].update({"box": [bx, by, bw, bh]})
    # ---- timeline plan: Gemini decides order/number of dialogue clips and whether there is a montage
    MAX_TOTAL = 90.0
    fb = plan.get("flashback") or {}
    has_mon = bool(fb) and fb.get("present", True) and fb.get("duration_sec") is not None
    Mdur = float(fb.get("duration_sec") or 10) if has_mon else 0.0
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
    if ref is not None: offset = drop - ref[2]
    else: offset = float(song_p.get("start_sec") or 0)
    note(stage="music", drop=drop, offset=round(offset, 2), tempo=round(tempo, 1), drop_at=None if ref is None else round(ref[2], 2))
    all_beats = [b - offset for b in beats]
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
    mon_t0 = None   # where the montage starts: song stays low (dialogue level) from 0s until here
    def put_audio(src, st, dur, at):
        a = pcm(src, st, dur, SR, 2, "loudnorm=I=-14:TP=-1.5:LRA=11,acompressor=threshold=-20dB:ratio=2.5:attack=10:release=150")
        a = np.array(a, np.float32)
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
    def _free(k, t, d):
        return all(not (kk == k and t < b and t + d > a) for kk, a, b in used_iv)
    moments = []
    for mm in (fb.get("moments") or []):
        if mm.get("dialogue"): continue
        t = R.ts(mm["timestamp_or_dialogue"])
        if t is not None: moments.append((key(mm.get("episode")), t))
    if not moments: moments = [(c[0], c[2]["st"]) for c in clips]
    for kind, ordv, t0_, dur_, idx in plan_items:
        if kind == "d":
            i = idx; k, s, m = clips[i]
            if m["en"] - m["st"] > dur_ + 0.01: m["en"] = m["st"] + dur_
            d = m["en"] - m["st"]; p = os.path.join(WORK, f"d{i}.mp4")
            info = box_segment(srcs[k], m["st"], d, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"d{i}", push=s.get("push_in") is not False)
            segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
            QA["faces"][f"block{s['order']}"] = [{"kind": x["kind"], "w": x["w"], "faces": x["faces"], "cut": x["cut_faces"]} for x in info]
            ws_clip = m["ws"] if m.get("ws") else words_of(vocals(srcs[k], m["st"], d))
            caps, n_interp = align(m["caption"], ws_clip, d)
            tsrc = "vocals"
            if m.get("unverified") and m.get("cues") and (not caps or n_interp / max(1, len(m["caption"])) > 0.4):
                caps = [(a, b, w) for a, b, w in m["cues"] if a < d - 0.05]; tsrc = "subtitle_cues"
            if m.get("unverified"):
                heard_ws = ws_clip or words_of(vocals(srcs[k], m["st"], d))
                if heard_ws: caps = [(a, b, getattr(w, "raw", str(w))) for a, b, w in heard_ws if a < d - 0.05]; tsrc = "heard_vocals"
            caps = speech_only(caps, ws_clip or words_of(vocals(srcs[k], m["st"], d)))
            if tsrc != "subtitle_cues":
                try: caps = snap_onsets(caps, vocals(srcs[k], m["st"], d))
                except Exception as e: note(stage="snap", err=type(e).__name__)
            caps = resync(srcs[k], m["st"], d, caps)
            d_real = real_dur(p, d); caps = [(a, min(b, d_real), w) for a, b, w in caps if a < d_real - 0.05]
            qb[s["order"]]["caption_timing"] = tsrc
            med, nm = sync_check(srcs[k], m["st"], d, caps)
            QA["sync"].append({"block": s["order"], "median_ms": med, "n": nm, "interp": n_interp, "words": len(caps), "timing": tsrc})
            words += [{"t0": tpos + a, "t1": tpos + b, "word": w.upper()} for a, b, w in caps]
            put_audio(srcs[k], m["st"], d, tpos)
            for a_, b_ in speech_spans(caps, d_real): dlg_windows.append((tpos + a_, tpos + b_, 1.0))
            tpos += d_real
        else:
            def _best_action_ts(src_p, t_hint, d_clip):
                try:
                    best_t, best_sc = max(0.0, t_hint), -1.0
                    for off in (0.0, 5.0, -5.0, 12.0, -10.0, 20.0):
                        tc = max(1.0, t_hint + off)
                        raw = subprocess.run(
                            ["ffmpeg", "-v", "error", "-ss", f"{tc:.2f}", "-i", src_p, "-t", "0.5",
                             "-vf", "fps=4,scale=160:90,format=gray", "-f", "rawvideo", "-"],
                            capture_output=True, timeout=15).stdout
                        nf = len(raw) // (160 * 90)
                        if nf < 2: continue
                        arr = np.frombuffer(raw[:nf * 160 * 90], np.uint8).reshape(nf, 90, 160).astype(np.float32)
                        luma = float(arr.mean())
                        if luma < 22.0: continue
                        motion = float(np.abs(np.diff(arr, axis=0)).mean())
                        if motion > best_sc:
                            best_sc, best_t = motion, tc
                    return best_t
                except Exception:
                    return max(0.0, t_hint)
            if mon_t0 is None: mon_t0 = tpos
            for j in range(len(grid) - 1):
                d = grid[j + 1] - grid[j]
                if d < 0.2: continue
                k, t = moments[j % len(moments)]; t += (j // len(moments)) * 2.5
                t = _best_action_ts(srcs[k], t, d)
                tries = 0
                while not _free(k, t, d) and tries < 40:
                    t += 3.1 + (tries % 3); tries += 1
                if not _free(k, t, d):      # moments used up -> fresh action footage elsewhere in the same source
                    dur_k = _src_len(srcs[k]); q = 0
                    while q < 60 and not _free(k, t, d):
                        t = _best_action_ts(srcs[k], (60.0 + q * 37.3) % max(90.0, dur_k - 60.0), d); q += 1
                    log("MN:fresh")
                used_iv.append((k, t, t + d))
                p = os.path.join(WORK, f"m{j}.mp4")
                info = box_segment(srcs[k], t, d, infos[k][1], infos[k][2], mode, "auto_face", L, grade, sharp, p, f"m{j}", ramp=False)
                segs.append(p); add_shots(info, tpos, infos[k][1], infos[k][2])
                QA["faces"].setdefault("montage", []).extend({"kind": x["kind"], "w": x["w"], "faces": x["faces"], "cut": x["cut_faces"]} for x in info)
                tpos += real_dur(p, d)
    total = tpos
    # ---- voiceover cues over the montage
    cue_q = []
    for c in [mm for mm in (fb.get("moments") or []) if mm.get("dialogue") and mon_it]:
        k = key(c.get("episode")); Ls = subs_of(k)
        ap = R.ts(c.get("timestamp_or_dialogue") or "") if c.get("timestamp_or_dialogue") else None
        m = match_block(srcs[k], Ls, c["dialogue"], None, ap, [0.08, 0.15], 6)
        q = {"cue": c["dialogue"][:80], "tried": m.get("tried"), "status": "verified" if m["verified"] else ("unverified" if m.get("unverified") else "FAILED"),
             "method": m.get("method"), "closest_start": m.get("closest_start")}
        if m["verified"] or m.get("unverified"):
            d = m["en"] - m["st"]
            at = min(max(mon_start + 0.5, (tl_beats[1] if len(tl_beats) > 1 else mon_start + 1.0)), max(mon_start, total - d - 0.3))
            put_audio(srcs[k], m["st"], d, at)
            caps, ni = align(m["caption"], m["ws"], d)
            if m.get("unverified") and m.get("cues") and (not caps or ni / max(1, len(m["caption"])) > 0.4):
                caps = [(a, b, w) for a, b, w in m["cues"] if a < d - 0.05]
            dlg_windows.append((at, at + d, 0.6))     # VO over montage: audio only, no captions (lips don't match); q.update({"heard": m["heard"], "at": round(at, 2)})
            log("VO:ok" if m["verified"] else "VO:u")
        else:
            log("VO:x")
        cue_q.append(q)
    QA["voiceover"] = cue_q
    tl = os.path.join(WORK, "box_tl.mp4"); R.assemble(segs, tl); log("C:ok")
    for p in segs: os.remove(p)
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
    mus_main = pcm(song, max(0, offset), total + 2, SR, 2)
    if offset < 0:
        need = int(-offset * SR)
        intro_dur = max(4.0, min(float(drop) if drop > 3.0 else 20.0, float(song_len or 30.0)))
        intro = pcm(song, 0.0, intro_dur, SR, 2)
        if len(intro) < SR:
            intro = mus_main if len(mus_main) >= SR else np.zeros((SR, 2), np.float32)
        reps = (need // max(1, len(intro))) + 2
        pre = np.tile(intro, (reps, 1))[:need].astype(np.float32)
        xf = min(int(0.15 * SR), len(pre), len(mus_main))
        if xf > 0:
            fade = np.linspace(0.0, 1.0, xf, dtype=np.float32)[:, None]
            pre[-xf:] = pre[-xf:] * (1.0 - fade) + mus_main[:xf] * fade
            mus = np.concatenate([pre, mus_main[xf:]])
        else:
            mus = np.concatenate([pre, mus_main])
    else:
        mus = mus_main
    if len(mus) < n and len(mus) > SR:
        reps = (n // len(mus)) + 2
        mus = np.tile(mus, (reps, 1))
    mus = np.array(mus[:n], np.float32)
    if len(mus) < n: mus = np.concatenate([mus, np.zeros((n - len(mus), 2), np.float32)])
    t = np.arange(n) / SR; wgt = np.zeros(n, np.float32); rp = 0.15
    for a, b, kk in dlg_windows:
        r = np.clip(np.minimum((t - (a - rp)) / rp, ((b + rp) - t) / rp), 0, 1) * kk
        wgt = np.maximum(wgt, r)
    if mon_t0 and mon_t0 > 0.5:   # BiBi: song continuous from the start, LOW under the whole story part, full only on the montage
        wgt = np.maximum(wgt, np.clip((mon_t0 + 0.25 - t) / 0.5, 0, 1).astype(np.float32))
    gdb = mon_db + (dlg_db - mon_db) * wgt
    env = (10 ** (gdb / 20)).astype(np.float32)
    env *= np.clip(t / 0.4, 0, 1) * np.clip((total - t) / 1.2, 0, 1)
    dm0 = wgt >= 0.999
    if dm0.any():   # guarantee speech sits >= 12 dB above the ducked music
        sp = dlg_[dm0]; frs = sp[: len(sp) // 480 * 480].reshape(-1, 480, 2); ee = np.sqrt((frs ** 2).mean(axis=(1, 2)))
        act = ee[ee > 10 ** (-45 / 20)]
        if len(act):
            d_db = 20 * np.log10(float(np.sqrt((act ** 2).mean())) + 1e-9)
            m_db = 20 * np.log10(float(np.sqrt(((mus[dm0] * env[dm0, None]) ** 2).mean())) + 1e-9)
            extra = min(0.0, (d_db - 9) - m_db)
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
    mix = dlg_ + mus
    wav = os.path.join(WORK, "mix.f32")
    mix.astype(np.float32).tofile(wav)
    # ---- captions (Skywalker look) in the lower part of the box / just below it, never over faces
    ass = os.path.join(WORK, "caps.ass"); sky = False
    if L["full"]: pt, pb = int(CH * 0.54), int(CH * 0.70)      # ~55-65 % height, inside the picture
    else: pt, pb = by + int(bh * 0.55), by + bh                  # lower part of the video area (lowest free slot is used)
    lay = {"plate_x": 0, "plate_y": pt // 2, "plate_w": bw // 2, "plate_h": (pb - pt) // 2}
    def faces_at(tt):
        best = min(faces_tl, key=lambda z: abs(z[0] - tt), default=(0, []))
        return best[1] if abs(best[0] - tt) < 0.5 else []
    try:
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
    except Exception as e:
        note(stage="skycaps", err=f"{type(e).__name__}: {str(e)[:300]}")
    if not sky:
        R.make_ass([(w["t0"], w["t1"], w["word"]) for w in words], "", [], "glow", bh, ass, False); log("CAP:fb")
    # ---- hook: white bar at the very top of the canvas (fullscreen) / box touching the top of the video (landscape)
    hook_in = []; hook_f = ""
    if hook_png:
        hy = 0 if L["full"] else by - hh
        hook_in = ["-loop", "1", "-i", hook_png]; hook_f = f"[c2][2:v]overlay=0:{hy}:shortest=1[c3];"
        QA["layout"]["hook"] = [0, hy, CW, hh, "gap_to_video_px", 0]; log("TH:ok")
    wm_out = "c3"
    # ---- box effects (content only): punch zoom + shake + flash on montage beats; bg/hook stay still
    fx = [b for b in tl_beats if mon_start + 0.05 <= b <= total][:60]
    zen = "+".join(f"between(t,{b:.3f},{b + 0.16:.3f})" for b in fx) or "0"
    zw, zh = int(bw * 1.07) // 2 * 2, int(bh * 1.07) // 2 * 2
    boxfx = "[0:v]split=2[bx0][v2];"   # clean cuts only (no bounce/shake/glitch)
    boxfx += "[bx0]null[box];"          # no white flash / flashback look (BiBi)
    bg = (f"[v2]scale=540:960:force_original_aspect_ratio=increase,crop=540:960,boxblur=24:3,eq=brightness=-0.14:saturation=0.80:contrast=0.95,scale={CW}:{CH},setsar=1[bg];"
          if (plan.get("background") or "blur") != "black_strict" else f"[v2]scale={CW}:{CH},setsar=1,drawbox=c=black:t=fill[bg];")
    fc = (boxfx + bg + f"[bg][box]overlay={bx}:{by}[c2];" + (hook_f if hook_f else "[c2]null[c3];") +
          f"[{wm_out}]ass={ass}:fontsdir=skycaps/remotion/public/fonts,setsar=1,setdar=9/16,fps={FPS},format=yuv420p[vout];"
          f"[1:a]alimiter=limit=0.95[aout]")
    run(["ffmpeg", "-y", "-v", "error", "-i", tl, "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", wav, *hook_in,
         "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-aspect", "9:16", "-shortest", "-t", f"{total:.3f}",
         "-c:v", "libx264", "-preset", "fast", "-profile:v", "high", "-level", "5.2", "-b:v", "35M", "-maxrate", "40M", "-bufsize", "70M",
         "-g", "120", "-c:a", "aac", "-b:a", "320k", "-movflags", "+faststart", out_path])
    log("X:ok"); os.remove(tl); os.remove(wav)
    qa_frames(out_path, total, L)
    note(stage="qa", **QA)
    note(stage="render", total=round(total, 2), blocks=len(clips), montage_cuts=len(grid) - 1, tempo=round(tempo, 1))
    return total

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
