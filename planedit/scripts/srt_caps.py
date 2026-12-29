"""Caption words from the English subtitle file, timed by the clip's own audio (BiBi Dec 20).

When a real English subtitle exists (embedded track or downloaded file), the caption text is ALWAYS the
subtitle's own words. Speech recognition only supplies the timing: its heard words are lined up with the
subtitle words (dynamic-programming alignment with fuzzy word matching), and every subtitle word it did not
hear (quiet voice, fast back-and-forth, music on top) is placed inside its own subtitle cue, shifted by the
offset measured from the matched words. No spoken subtitle line inside the cut is ever dropped.
Pure data in -> data out (no audio, no models), so it is unit tested directly."""
import difflib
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


def srt_caption(cues, st, d, heard, margin=8.0, min_fit=0.50):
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


def _prob(w):
    p = getattr(w, "prob", None)
    try:
        return None if p is None else float(p)
    except Exception:
        return None


def _edit(a, b):
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def near_variant(sub_keys, heard_keys):
    """True when the heard words are the same word(s) as the subtitle words: same spelling, a near spelling or
    inflection (colour/color, going/goin', die/died, bit/but), or one word split into pieces (sandman / sand men)."""
    a = "".join(sub_keys); b = "".join(heard_keys)
    if not a or not b:
        return False
    if a == b:
        return True
    dist = _edit(a, b)
    if dist <= 1:
        return True
    if dist <= 2 and min(len(a), len(b)) >= 5 and _sim_fn()(a, b) >= 0.7:
        return True
    # short words are often misheard by one or two sounds (bit/put, when/with, him/them)
    if len(sub_keys) == 1 and len(heard_keys) == 1 and max(len(a), len(b)) <= 4 and dist <= 3:
        return True
    return False


HEARD_MIN_PROB = 0.45     # a heard word below this confidence never replaces a subtitle word
HEARD_MIN_GAP = 0.3       # ... and it must beat the audio's support for the subtitle word by this much
SUB_SUPPORT_MAX = 0.5     # ... while the audio supports the subtitle word less than this
UNSUPPORTED_MAX = 0.1     # an unheard subtitle word at or below this audio support is not spoken
EDGE_ADD_MIN_PROB = 0.6   # spoken words missing at the clip start/end are added only when this confident


def prefer_heard_words(caps, heard, support=None, min_prob=HEARD_MIN_PROB):
    """Caption words that follow what is actually spoken (English audio).

    caps: [(t0, t1, word)] clip-relative caption words (subtitle wording).
    heard: [(t0, t1, word)] clip-relative words of a real transcription pass on this clip's own audio; a word may
           carry its recognition probability (attribute .prob).
    support: optional fn(t0, t1, subtitle_word) -> probability that the subtitle word is spoken there (forced
           alignment of the subtitle wording on the same audio), or None when it cannot be measured.
    Only a caption span bracketed on both sides by caption words that the heard words match exactly is changed,
    and only when the heard words there clearly say something else: not a spelling/inflection variant, not a
    split/joined word, every heard word confident, and (when measurable) the audio supports the heard words
    clearly better than the subtitle words. The replacement words take the heard words' own times.
    -> (caps, n_changed_spans)"""
    caps = [(float(a), float(b), w) for a, b, w in (caps or [])]
    H = [(float(h[0]), float(h[1]), h[2]) for h in (heard or [])]
    if not caps or not H:
        return caps, 0
    A = [_key(c[2]) for c in caps]; B = [_key(h[2]) for h in H]
    sm = difflib.SequenceMatcher(None, A, B, autojunk=False)
    ops = [o for o in sm.get_opcodes()]
    out, changed = [], 0
    for n, (op, i1, i2, j1, j2) in enumerate(ops):
        if op == "equal":
            # keep the caption word, but a caption word whose time drifted off its heard word is not moved here
            out.extend(caps[i1:i2]); continue
        if op == "delete":
            # a subtitle word the transcription did not hear is dropped only when the audio itself gives it
            # (almost) no support and the words on both sides are matched heard words
            left_ok = n > 0 and ops[n - 1][0] == "equal"
            right_ok = n + 1 < len(ops) and ops[n + 1][0] == "equal"
            drop = False
            if left_ok and right_ok and support is not None:
                try:
                    sup = [support(a, b, w) for a, b, w in caps[i1:i2]]
                except Exception:
                    sup = [None]
                if sup and all(x is not None and float(x) <= UNSUPPORTED_MAX for x in sup):
                    drop = True
            if drop:
                changed += 1; continue
            out.extend(caps[i1:i2]); continue
        if op == "insert":
            # confident words spoken at the very start / end of the clip that the captions do not have are added
            h_span = H[j1:j2]
            edge = (i1 == 0 and i2 == 0) or (i1 == len(caps) and i2 == len(caps))
            probs = [_prob(h[2]) for h in h_span]
            if edge and caps and all(p is not None and p >= EDGE_ADD_MIN_PROB for p in probs) and \
                    all(_key(h[2]) for h in h_span):
                at_start = i1 == 0
                if at_start:
                    # forced alignment on captions that missed the opening word can pull caps[0][0] early into that word
                    ok = (h_span[-1][1] <= caps[0][0] + 0.15) or (
                        h_span[0][0] < caps[0][0] and h_span[-1][1] <= caps[0][1] + 0.05
                    )
                else:
                    ok = (h_span[0][0] >= caps[-1][1] - 0.15) or (
                        h_span[-1][1] > caps[-1][1] and h_span[0][0] >= caps[-1][0] - 0.05
                    )
                if ok:
                    changed += 1
                    if at_start and h_span[-1][1] > caps[0][0]:
                        c0a, c0b, c0w = caps[0]
                        caps[0] = (min(h_span[-1][1], max(c0a, c0b - 0.08)), c0b, c0w)
                    elif (not at_start) and out and out[-1][1] > h_span[0][0]:
                        la, lb, lw = out[-1]
                        out[-1] = (la, max(la + 0.08, h_span[0][0]), lw)
                    for a, b, w in h_span:
                        raw = str(getattr(w, 'raw', '') or w).strip().strip(',.;:!?"')
                        if raw:
                            raw = raw[:1].upper() + raw[1:]
                            out.append((a, max(b, a + 0.08), raw))
                    continue
            out.extend(caps[i1:i2]); continue
        if op != "replace":
            out.extend(caps[i1:i2]); continue
        left_ok = n > 0 and ops[n - 1][0] == "equal"
        right_ok = n + 1 < len(ops) and ops[n + 1][0] == "equal"
        sub_span = caps[i1:i2]; h_span = H[j1:j2]
        keep = not (left_ok and right_ok)
        if not keep and near_variant(A[i1:i2], B[j1:j2]):
            keep = True
        probs = [_prob(h[2]) for h in h_span]
        if not keep and any(p is None or p < min_prob for p in probs):
            keep = True
        if not keep and any(not b for b in B[j1:j2]):
            keep = True
        if not keep and support is not None:
            try:
                sup = [support(a, b, w) for a, b, w in sub_span]
            except Exception:
                sup = [None]
            sup = [s for s in sup if s is not None]
            if not sup:
                keep = True
            else:
                s_sub = min(float(s) for s in sup)
                if s_sub >= SUB_SUPPORT_MAX or min(probs) - s_sub < HEARD_MIN_GAP:
                    keep = True
        if keep:
            out.extend(sub_span); continue
        changed += 1
        for a, b, w in h_span:
            raw = str(getattr(w, 'raw', '') or w).strip().strip(',.;:!?"')
            sw = str(sub_span[0][2]) if sub_span else ""
            if sw[:1].isupper() and raw[:1].islower():
                raw = raw[:1].upper() + raw[1:]
            if sw[-1:] in ",.;:!?" and raw[-1:] not in ",.;:!?":
                raw += sw[-1]
            out.append((a, max(b, a + 0.08), raw))
    out.sort(key=lambda c: c[0])
    return out, changed
