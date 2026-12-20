"""Caption words from the English subtitle file, timed by the clip's own audio (BiBi Dec 20).

When a real English subtitle exists (embedded track or downloaded file), the caption text is ALWAYS the
subtitle's own words. Speech recognition only supplies the timing: its heard words are lined up with the
subtitle words (dynamic-programming alignment with fuzzy word matching), and every subtitle word it did not
hear (quiet voice, fast back-and-forth, music on top) is placed inside its own subtitle cue, shifted by the
offset measured from the matched words. No spoken subtitle line inside the cut is ever dropped.
Pure data in -> data out (no audio, no models), so it is unit tested directly."""
import re
import statistics
import unicodedata

_TAG = re.compile(r"\{[^}]*\}|<[^>]+>")
_SDH = re.compile(r"\[[^\]]*\]|\([^)]*\)")                       # [music], (laughs), (whispering)
_SONG = re.compile(r"[\u266a\u266b#]")                           # sung lyrics are not dialogue
_SPEAKER = re.compile(r"(^|\s|-)\s*[A-Z][A-Z0-9 .'\-]{1,24}:\s+")  # "MAN: ", "OFFICER 2: "
_DASH = re.compile(r"(^|\s)-+\s*")


def _key(w):
    s = unicodedata.normalize("NFKD", str(w or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def clean_cue(text):
    """Subtitle cue text -> spoken words only (no formatting tags, sound descriptions, speaker labels, lyrics)."""
    t = _TAG.sub(" ", str(text or "")).replace("\\N", " ").replace("\\n", " ").replace("\n", " ")
    if _SONG.search(t):
        return ""
    t = _SDH.sub(" ", t)
    t = _SPEAKER.sub(r"\1 ", t)
    t = _DASH.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t if re.search(r"[A-Za-z0-9]", t) else ""


def cue_words(cues, lo, hi):
    """Words of every cue overlapping [lo, hi] (source seconds), each with a proportional time inside its cue.
    -> [(t0, t1, word, cue_no)]"""
    out = []
    for n, row in enumerate(cues or []):
        try:
            a, b, tx = float(row[0]), float(row[1]), row[2]
        except Exception:
            continue
        if b < lo or a > hi:
            continue
        ws = [w for w in clean_cue(tx).split() if _key(w)]
        if not ws:
            continue
        b = max(b, a + 0.2)
        wt = [len(_key(w)) + 1 for w in ws]
        tot = float(sum(wt)); t = a
        for w, x in zip(ws, wt):
            d = (b - a) * x / tot
            out.append((t, t + d, w, n)); t += d
    return out


def _sim_fn():
    try:
        from rapidfuzz import fuzz
        return lambda x, y: fuzz.ratio(x, y) / 100.0
    except Exception:
        import difflib
        return lambda x, y: difflib.SequenceMatcher(None, x, y).ratio()


def align_words(sub, heard, offset=0.0, tol=2.5, min_sim=0.6):
    """In-order best alignment of subtitle words to heard words (both lists of (t0, t1, word, ...)).
    A pair may match only when the words are similar (>= min_sim) and the heard time is within tol of the
    subtitle time + offset. -> [(i_sub, j_heard, sim)]"""
    sim = _sim_fn()
    A = [_key(w[2]) for w in sub]; B = [_key(w[2]) for w in heard]
    n, m = len(A), len(B)
    if not n or not m:
        return []
    S = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        ta = float(sub[i - 1][0]) + offset
        Si, Sp = S[i], S[i - 1]
        for j in range(1, m + 1):
            best = Sp[j] if Sp[j] >= Si[j - 1] else Si[j - 1]
            if abs(float(heard[j - 1][0]) - ta) <= tol:
                s = 1.0 if A[i - 1] == B[j - 1] else sim(A[i - 1], B[j - 1])
                if s >= min_sim and Sp[j - 1] + s > best:
                    best = Sp[j - 1] + s
            Si[j] = best
    pairs, i, j = [], n, m
    while i > 0 and j > 0:
        if S[i][j] == S[i - 1][j]:
            i -= 1
        elif S[i][j] == S[i][j - 1]:
            j -= 1
        else:
            s = 1.0 if A[i - 1] == B[j - 1] else sim(A[i - 1], B[j - 1])
            pairs.append((i - 1, j - 1, s)); i -= 1; j -= 1
    return pairs[::-1]


def srt_caption(cues, st, d, heard, margin=8.0, min_fit=0.25):
    """Caption words for the cut source[st, st+d] from the subtitle cues, timed by heard words.

    heard: [(t0, t1, word)] clip-relative (speech recognition on this clip's audio, may be wrong or empty).
    -> (caps, info). caps = [(t0, t1, subtitle_word)] clip-relative, or None when the subtitle has no words in
    the cut or clearly does not belong to this audio (then the caller keeps its heard-word captions)."""
    st, d = float(st), float(d)
    W = [(a - st, b - st, w, n) for a, b, w, n in cue_words(cues, st - margin, st + d + margin)]
    heard = [(float(a), float(b), str(getattr(w, "raw", "") or w)) for a, b, w in (heard or [])]
    info = {"sub_words": 0, "matched": 0, "offset": 0.0, "heard": len(heard), "used": False}
    if not W:
        return None, info
    # pass 1: wide search -> constant subtitle-vs-audio offset (another release can be shifted a little)
    offset = 0.0
    p1 = align_words(W, heard, 0.0, tol=margin)
    strong = [float(heard[j][0]) - float(W[i][0]) for i, j, s in p1 if s >= 0.8]
    if len(strong) >= 2 or (strong and len(heard) <= 3):
        offset = statistics.median(strong)
    # pass 2: tight alignment around the measured offset
    pairs = align_words(W, heard, offset, tol=1.5)
    t = [None] * len(W)
    for i, j, s in pairs:
        t[i] = (heard[j][0], heard[j][1])
    inside = [i for i, w in enumerate(W) if -0.3 <= w[0] + offset < d - 0.05]
    heard_in = [h for h in heard if -0.05 <= h[0] < d]
    matched_in = sum(1 for i in inside if t[i])
    info.update({"offset": round(offset, 3), "matched": matched_in})
    if not inside:
        return None, info
    if len(heard_in) >= 6 and matched_in < min_fit * min(len(heard_in), len(inside)):
        info["reason"] = "subtitle_does_not_fit_audio"
        return None, info
    anchors = [i for i in range(len(W)) if t[i]]
    for i in range(len(W)):
        if t[i]:
            continue
        prv = max((k for k in anchors if k < i), default=None)
        nxt = min((k for k in anchors if k > i), default=None)
        if (prv is not None and nxt is not None and W[nxt][3] - W[prv][3] <= 1
                and 0.0 <= t[nxt][0] - t[prv][1] <= 4.0):
            g0, g1 = t[prv][1], t[nxt][0]; step = (g1 - g0) / (nxt - prv)
            a = g0 + step * (i - prv - 1)
            t[i] = (a, a + max(0.12, step))
        else:
            t[i] = (W[i][0] + offset, W[i][1] + offset)      # not heard: its own cue time (shifted), never dropped
    caps, prev = [], -1.0
    for i, w in enumerate(W):
        a, b = t[i]
        if not (-0.3 <= a < d - 0.05):
            continue
        a = max(0.0, a, prev + 0.04)
        if a >= d - 0.02:
            continue
        b = min(d, max(b, a + 0.12))
        caps.append((a, b, w[2])); prev = a
    info.update({"sub_words": len(caps), "used": bool(caps)})
    return (caps or None), info
