"""Pre-download plan check + auto-fix (BiBi Dec 21). Runs in seconds BEFORE a movie is pulled from Telegram.
  1. banned titles: only SHA-256 hashes of the normalised title are kept here (no plain names in a public repo)
  2. length: a dialogue edit always gets a 9-10 s montage so the video clears the 25 s minimum
  3. subtitle line check: real English .srt (OpenSubtitles keys, then free public .srt). A misquoted line or a wrong
     approx_time is repaired in memory (exact subtitle text + time), by the AI finder when the words are off.
     No .srt anywhere -> nothing is blocked; the render's own embedded subs / speech-to-AI path takes over.
Exact reference copies and dialogue-free (music-only) plans skip step 3. Logs are short codes only."""
import hashlib, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BANNED_TITLE_SHA256 = frozenset({
    "0bd8b2e19931fe065ab5bc50a5e0880f89f4cc812bb6b31a68c4e723cf7633f7",
})
MONTAGE_MIN, MONTAGE_MAX = 9, 10
MIN_TOTAL_SEC = 25.0
LINE_OK = 85.0            # fuzzy score: planned line really is in the subtitles
TIME_OK = 150.0           # s: approx_time this close to the real line is fine
DEFAULT_CAP = 30.0


def log(c):
    print(c, flush=True)


def _norm(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def title_hash(t):
    return hashlib.sha256(_norm(t).encode()).hexdigest()


def is_banned(plan, banned=None):
    """title, search queries and every 1-3 word run inside them (catches sequels / 'name + year' queries)."""
    banned = BANNED_TITLE_SHA256 if banned is None else banned
    texts = [plan.get("title")] + list(plan.get("search_queries") or [])
    texts += [s.get("search_query") for s in (plan.get("sources") or []) if isinstance(s, dict)]
    for t in texts:
        w = _norm(t).split()
        for n in (1, 2, 3):
            for i in range(len(w) - n + 1):
                if hashlib.sha256(" ".join(w[i:i + n]).encode()).hexdigest() in banned:
                    return True
    return False


def _sec(t):
    if t is None: return None
    if isinstance(t, (int, float)): return float(t)
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?\s*", str(t))
    if not m: return None
    h, mi, se, fr = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + int(se) + (float("0." + fr) if fr else 0.0)


def _hms(t):
    t = int(max(0, round(t)))
    return "%02d:%02d:%02d" % (t // 3600, t % 3600 // 60, t % 60)


def needs_line_check(plan):
    if plan.get("exact_cuts"): return False
    if (plan.get("mode") or "") == "music_only" or plan.get("language_free") is True: return False
    return any(str(s.get("dialogue_start_text") or "").strip() for s in plan.get("scenes") or [])


def fix_length(plan, est_dialogue=None):
    """dialogue edits: montage present with 9-10 s; returns list of change codes."""
    out = []
    if plan.get("exact_cuts") or not plan.get("scenes"):
        return out
    fb = plan.get("flashback")
    if not isinstance(fb, dict):
        fb = plan["flashback"] = {"present": False, "moments": [], "duration_sec": None}
    if not fb.get("moments"):         # no shots planned: take shots right after the last scene (same moment)
        last = max(plan["scenes"], key=lambda s: s.get("order", 0))
        ap = _sec(last.get("approx_time"))
        if ap is not None:
            ep = last.get("episode")
            fb["moments"] = [{"episode": ep, "timestamp_or_dialogue": _hms(ap + 40 + 9 * k)} for k in range(7)]
            fb["present"] = True; out.append("mshots")
    if fb.get("moments"):
        d = fb.get("duration_sec")
        try: d = float(d)
        except Exception: d = None
        if d is None or d < MONTAGE_MIN or d > MONTAGE_MAX:
            fb["duration_sec"] = MONTAGE_MAX; out.append("mdur")
        fb["present"] = True
    if est_dialogue is not None and est_dialogue + float(fb.get("duration_sec") or 0) < MIN_TOTAL_SEC:
        out.append("short")
    return out


def _windows(cues, text):
    """[(score, start_sec, end_sec, i, j)] best windows of 1-3 cues for one line."""
    try:
        from rapidfuzz import fuzz
        ratio, partial = fuzz.ratio, fuzz.partial_ratio
    except Exception:
        import difflib
        ratio = lambda a, b: difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() * 100
        partial = ratio
    c = _norm(text); out = []
    if not c: return out
    for i in range(len(cues)):
        for k in (1, 2, 3):
            if i + k > len(cues): break
            txt = _norm(" ".join(x[2] for x in cues[i:i + k]))
            if not txt: continue
            sc = partial(c, txt) if len(c) < len(txt) else ratio(c, txt)
            if sc >= LINE_OK - 25: out.append((float(sc), float(cues[i][0]), float(cues[i + k - 1][1]), i, i + k - 1))
    return out


def _locate(cues, text, approx):
    """best real occurrence of a line: highest score, ties -> nearest approx. -> (score, st, en) or None"""
    w = _windows(cues, text)
    if not w: return None
    top = max(x[0] for x in w)
    best = [x for x in w if x[0] >= top - 0.5]
    if approx is not None: best.sort(key=lambda x: abs(x[1] - approx))
    return best[0][0], best[0][1], best[0][2]


def check_scene(s, cues, finder=None, env=None):
    """-> change code or "" (scene dict repaired in place)."""
    st_txt, en_txt = s.get("dialogue_start_text") or "", s.get("dialogue_end_text") or ""
    ap = _sec(s.get("approx_time"))
    a = _locate(cues, st_txt, ap)
    b = _locate(cues, en_txt, a[1] if a else ap) if en_txt and _norm(en_txt) != _norm(st_txt) else a
    good = a and b and a[0] >= LINE_OK and b[0] >= LINE_OK and b[2] >= a[1] - 1
    if good:
        if ap is None or abs(a[1] - ap) > TIME_OK:
            s["approx_time"] = _hms(a[1]); return "time"
        return ""
    if finder is None:
        import ai_scene_finder as AISF
        finder = AISF.find_dialogue_in_subtitles
    cap = float(s.get("max_clip_sec") or DEFAULT_CAP)
    try:
        r = finder(st_txt, en_txt, cues, cap, approx=ap, env=env)
    except Exception as e:
        log(f"PF:ai:{type(e).__name__}"); r = None
    if not r:
        return "nofix"
    a1, b2 = int(r["a1"]), int(r["b2"])
    st_out = (r.get("start_text") or str(cues[a1][2])).strip()
    en_out = (r.get("end_text") or str(cues[b2][2])).strip()
    if a1 < b2:
        if len(_norm(st_out).split()) < 4:
            parts = [str(cues[a1][2]).strip()]
            j = a1 + 1
            while j <= b2 and len(_norm(" ".join(parts)).split()) < 4:
                parts.append(str(cues[j][2]).strip()); j += 1
            st_out = " ".join(p for p in parts if p)
        if len(_norm(en_out).split()) < 4:
            parts = [str(cues[b2][2]).strip()]
            j = b2 - 1
            while j >= a1 and len(_norm(" ".join(parts)).split()) < 4:
                parts.insert(0, str(cues[j][2]).strip()); j -= 1
            en_out = " ".join(p for p in parts if p)
    s["dialogue_start_text"] = st_out
    s["dialogue_end_text"] = en_out
    s["approx_time"] = _hms(r["st"])
    return "ai"


def _scene_cues(plan, fetchers, cache):
    def get(k):
        if k in cache: return cache[k]
        cues = []
        for f in fetchers:
            try: cues = f(plan, k) or []
            except Exception as e: log(f"PF:subs:{type(e).__name__}"); cues = []
            if cues: break
        cache[k] = cues
        return cues
    return get


def default_fetchers():
    import opensubtitles as OS, public_subs as PS
    return [OS.fetch_subs, PS.fetch_public]


def preflight_plan(plan, fetchers=None, finder=None, env=None):
    """-> (plan, verdict, info). verdict: "banned" (skip, never download) or "ok". info: change codes for the report."""
    info = {"fixes": []}
    if is_banned(plan):
        log("PF:banned"); return plan, "banned", info
    if not needs_line_check(plan):
        info["fixes"] += fix_length(plan); log("PF:ok:noline"); return plan, "ok", info
    get = _scene_cues(plan, fetchers if fetchers is not None else default_fetchers(), {})
    est = 0.0; had = False
    for s in sorted(plan["scenes"], key=lambda s: s.get("order", 0)):
        cues = get(s.get("episode"))
        if not cues:
            info["fixes"].append("nosubs"); continue
        had = True
        code = check_scene(s, cues, finder, env)
        if code: info["fixes"].append(f"s{s.get('order')}:{code}")
        a = _locate(cues, s.get("dialogue_start_text"), _sec(s.get("approx_time")))
        b = _locate(cues, s.get("dialogue_end_text") or s.get("dialogue_start_text"), a[1] if a else None)
        if a and b and b[2] >= a[1]: est += min(b[2] - a[1] + 1.5, float(s.get("max_clip_sec") or DEFAULT_CAP))
    info["fixes"] += fix_length(plan, est if had else None)
    log("PF:" + ("fix:" + ",".join(info["fixes"]) if info["fixes"] else "ok"))
    return plan, "ok", info
