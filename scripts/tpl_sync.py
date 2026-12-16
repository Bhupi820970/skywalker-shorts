"""Exact dialogue seconds from the movie file's OWN audio (local whisper, no API).
Subtitle files are often from another release, so their seconds can be off. For every dialogue scene we pull
only that scene's audio from Telegram, transcribe it locally with word times, and line the words up with the
reference's spoken words (template speech_captions). Each shot then gets the exact movie second, so lips match."""
import os, re, gzip, json, difflib, asyncio, subprocess, statistics as st
import tgstream as T

_M = None
def _model():
    global _M
    if _M is None:
        from faster_whisper import WhisperModel
        _M = WhisperModel(os.environ.get("SYNC_MODEL", "small.en"), device="cpu", compute_type="int8")
    return _M

def norm(w): return re.sub(r"[^a-z0-9']", "", w.lower())

def _pcm(path):
    # decode with ffmpeg ourselves (faster-whisper's own PyAV decoder breaks on some av versions: 'metadata_errors')
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0

def transcribe(wav):
    segs, _ = _model().transcribe(_pcm(wav), language="en", word_timestamps=True, vad_filter=False, beam_size=5,
                              condition_on_previous_text=False, no_speech_threshold=0.9)
    out = []
    for s in segs:
        for w in (s.words or []):
            n = norm(w.word)
            if n: out.append((n, float(w.start), float(w.end)))
    return out

async def _cut_audio(c, msg, jobs, ext):
    size = msg.file.size; srv, port = await T._serve(c, msg, size); url = f"http://127.0.0.1:{port}/src{ext}"
    made = []
    try:
        for (t, d, out) in jobs:
            cmd = ["ffmpeg", "-y", "-v", "error", "-seekable", "1", "-ss", f"{max(0.0, t):.3f}", "-i", url, "-t", f"{d:.3f}",
                   "-map", "0:a:m:language:eng", "-vn", "-ac", "1", "-ar", "16000", out]
            for a in range(3):
                if a == 1: cmd[cmd.index("-map") + 1] = "0:a:0"      # no English tag: first audio track
                p = await asyncio.create_subprocess_exec(*cmd); rc = await p.wait()
                if rc == 0 and os.path.exists(out) and os.path.getsize(out) > 1000: made.append(out); break
                await asyncio.sleep(3)
    finally:
        srv.close()
    print(f"Y:cut {len(made)}/{len(jobs)} {T.STATS['bytes'] // T.CH}MB", flush=True)
    return made

def ref_words(tpl):
    out = []
    for c in tpl.get("speech_captions") or []:
        for w, a, b in c["words"]:
            n = norm(w)
            if n: out.append((n, float(a), float(b)))
    return out

def align(rw, sw):
    """matched (ref_time, src_time) pairs, longest common word runs only."""
    sm = difflib.SequenceMatcher(None, [x[0] for x in rw], [x[0] for x in sw], autojunk=False)
    return [(rw[b.a + j][1], sw[b.b + j][1]) for b in sm.get_matching_blocks() if b.size >= 2 for j in range(b.size)]

def srt_cues(path):
    txt = gzip.open(path, "rt", errors="ignore").read() if path.endswith(".gz") else open(path, errors="ignore").read()
    cues = []
    for blk in re.split(r"\n\s*\n", txt.replace("\r", "")):
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->", blk)
        if not m: continue
        t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + int(m[4]) / 1000
        words = [norm(w) for w in re.sub(r"<[^>]+>", " ", blk.split("-->", 1)[1].split("\n", 1)[-1]).split() if norm(w)]
        if len(words) >= 3: cues.append((t, words))
    return cues

def srt_delta(sw, cues):
    """how far the movie file is from the subtitle file: find the subtitle lines inside what was heard."""
    toks = [x[0] for x in sw]; ds = []; have = set(toks)
    for t, words in cues:
        n = len(words)
        if sum(1 for w in words if w in have) < max(2, int(n * 0.6)): continue
        for i in range(0, max(1, len(toks) - n + 1)):
            if difflib.SequenceMatcher(None, words, toks[i:i + n]).ratio() >= 0.8:
                ds.append(sw[i][1] - t); break
    if len(ds) < 2: return None
    m = st.median(ds); good = [d for d in ds if abs(d - m) < 1.5]
    return m if len(good) >= 2 else None

def sync(si, tpl, shots, fetch_msg, workdir, log=print):
    """Rewrites shots[i]['ts'] for dialogue shots in place. Returns {i: how} report."""
    rw = ref_words(tpl); mf = tpl.get("montage_from", 1e9); rep = {}
    old = {i: float(s["ts"]) for i, s in enumerate(shots) if s.get("ts") is not None}
    dia = [i for i, s in enumerate(shots) if s.get("src", "main") == "main" and s.get("ts") is not None and s["t0"] < mf - 0.01]
    if not rw or not dia: return rep
    groups, cur = [], [dia[0]]
    for i in dia[1:]:
        if abs(float(shots[i]["ts"]) - float(shots[cur[-1]]["ts"])) < 40: cur.append(i)
        else: groups.append(cur); cur = [i]
    groups.append(cur)
    srt = tpl.get("srt"); cues = srt_cues(os.path.join("templates", srt)) if srt and os.path.exists(os.path.join("templates", srt)) else []

    def windows(delta):
        jobs = []
        for g, ids in enumerate(groups):
            a = min(float(shots[i]["ts"]) for i in ids) + delta - 12
            b = max(float(shots[i]["ts"]) + shots[i]["t1"] - shots[i]["t0"] for i in ids) + delta + 12
            jobs.append((max(0.0, a), b - max(0.0, a), f"{workdir}/sync_{g}_{int(delta)}.wav"))
        return jobs

    async def pull(jobs):
        r = await fetch_msg()
        if not r: return []
        c, m = r
        try:
            ext = os.path.splitext(getattr(m.file, "name", None) or "x.mkv")[1] or ".mkv"
            return await _cut_audio(c, m, jobs, ext)
        finally:
            await c.disconnect()

    def solve(jobs, made):
        ok = 0
        for g, ids in enumerate(groups):
            a0, _, wav = jobs[g]
            if wav not in made: continue
            sw = [(n, a + a0, b + a0) for n, a, b in transcribe(wav)]
            r0 = min(shots[i]["t0"] for i in ids) - 0.3; r1 = max(shots[i]["t1"] for i in ids) + 0.3
            pairs = align([x for x in rw if r0 <= x[1] <= r1], sw)
            if len(pairs) < 3: log(f"Y:g{g} words {len(pairs)}"); continue
            offs = [s - r for r, s in pairs]; gm = st.median(offs)
            pairs = [(r, s) for r, s in pairs if abs((s - r) - gm) < 2.0]
            if len(pairs) < 3: continue
            ok += 1; est = {}
            for i in ids:
                p = [s - r for r, s in pairs if shots[i]["t0"] - 0.05 <= r < shots[i]["t1"]]
                if p: est[i] = st.median(p)
            for i in ids:
                if i in est: shots[i]["ts"] = round(shots[i]["t0"] + est[i], 3); shots[i]["win"] = 0; rep[i] = "words"
                else:   # no words in this shot: same scene clock as the nearest shot that has words
                    j = min(est or {None: 0}, key=lambda k: abs(k - i) if k is not None else 0)
                    o = est.get(j, gm); shots[i]["ts"] = round(shots[i]["t0"] + o, 3); shots[i]["win"] = 1.5; rep[i] = "scene"
            log(f"Y:g{g} shots {len(ids)} words-matched {len(est)} offset {gm:+.2f}")
        return ok

    jobs = windows(0.0); made = set(asyncio.run(pull(jobs)))
    if solve(jobs, made) < len(groups) and cues:
        ds = [d for g in range(len(groups)) if jobs[g][2] in made
              for d in [srt_delta([(n, a + jobs[g][0], b + jobs[g][0]) for n, a, b in transcribe(jobs[g][2])], cues)] if d is not None]
        if ds and abs(st.median(ds)) > 6:
            d = st.median(ds); log(f"Y:file vs subtitle {d:+.1f}s, pulling again")
            left = [g for g, ids in enumerate(groups) if not all(i in rep for i in ids)]
            j2 = windows(d); made2 = set(asyncio.run(pull([j2[g] for g in left])))
            solve(j2, made2)
    # montage shots picked from the subtitle file's own moments (from_srt) move by the same file-vs-subtitle shift
    sh = [float(shots[i]["ts"]) - old[i] for i, v in rep.items() if v == "words"]
    if sh:
        d = st.median(sh); n = 0
        for i, s in enumerate(shots):
            if s.get("from_srt") and s.get("ts") is not None and i not in rep: s["ts"] = round(old[i] + d, 3); n += 1
        log(f"Y:shift {d:+.2f}s applied to {n} montage shots")
    log(f"Y:done {sum(1 for v in rep.values() if v == 'words')} by words, {sum(1 for v in rep.values() if v == 'scene')} by scene, {len(dia) - len(rep)} unchanged")
    return rep
