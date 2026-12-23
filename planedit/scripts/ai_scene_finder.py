"""AI helper that finds a planned dialogue scene in the movie's REAL English subtitle cues (BiBi Dec 21).

Order: Gemini (every GEMINI_API_KEY.._15 x fast text models) -> Groq (GROQ_API_KEY.._2) -> OpenRouter
(OPENROUTER_API_KEY.._3) -> None. None means build2 uses its own no-API whole-film subtitle matcher.
A (key, model) pair that hits a limit (429 / quota / 503 / bad key) is skipped for the rest of THIS run only,
so the next run starts again with Gemini. The AI only names cue numbers; every answer is checked against the
real cues (they exist, right order, sane length, the cue text really carries the planned words) and the cut is
still confirmed by the clip's own audio in build2 before it is used. Exact-copy and scene/song-only plans never
come here. Public repo: coded logs only, never titles, prompts or keys."""
import json, os, re, time, urllib.error, urllib.request
from difflib import SequenceMatcher

# live text models checked Dec 21 2026: fast lite models first, slower thinking models after. The retired
# 2.0 / 2.5 flash models answer 404 and are left out; any model that answers 404 is skipped for the run.
GEMINI_MODELS = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-latest",
                 "gemini-3.5-flash", "gemini-3.8-flash"]
GROQ_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "llama-3.1-8b-instant"]
OPENROUTER_MODELS = ["openrouter/free", "~z-ai/glm-latest:free", "google/gemma-4-31b-it:free"]   # free router + free 1M / 262k models
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_KEYS = 15
FULL_CUES_MAX = 4000        # Gemini gets the whole subtitle file up to this many cues (1M context)
SMALL_CUES_MAX = 260        # Groq / OpenRouter get the best candidate windows only (small free limits)
MAX_ANSWERS = 4             # wrong answers tolerated before giving up to the local matcher
TIME_BUDGET = 420.0         # seconds per planned block; then the local matcher takes over
MIN_SPAN, PAD_SPAN = 4.0, 4.0
TEXT_MIN = 0.5              # low-confidence answers only: share of the planned start / end words in the chosen cues
TRUST_CONF = 0.75           # BiBi Dec 21: a confident semantic match is trusted even if the plan misquoted the line
RESCUE_MIN, RESCUE_MAX = 12.0, 24.0   # rescue scene length (asked for 15-22 s of natural dialogue)

_DEAD = set()               # (provider, key index, model) out of quota for this run (in memory = auto-recovery next run)
_COOLDOWN = {}              # (provider, key index, model) -> monotonic deadline after transient error (503/timeout)
TRANSIENT_BACKOFF = 30.0    # seconds before retrying a key/model after a transient error


def _is_dead(prov, i, mdl):
    tag = (prov, i, mdl)
    if tag in _DEAD or (prov, i, "*") in _DEAD or (prov, "*", mdl) in _DEAD:
        return True
    until = _COOLDOWN.get(tag)
    if until is not None:
        if time.monotonic() < until:
            return True
        _COOLDOWN.pop(tag, None)
    return False


def _mark_transient(tag):
    _COOLDOWN[tag] = time.monotonic() + TRANSIENT_BACKOFF


def log(c):
    print(c, flush=True)


class LimitHit(Exception):
    pass


class KeyBad(Exception):
    pass


class ModelGone(Exception):
    pass


class TransientError(LimitHit):
    pass


# ---------------- plan helpers ----------------
def bypass(plan):
    """True for exact-copy plans and plans without dialogue (scene-only / song-only montages)."""
    if not isinstance(plan, dict) or plan.get("exact_cuts"):
        return True
    for s in plan.get("scenes") or []:
        if isinstance(s, dict) and str(s.get("dialogue_start_text") or "").strip():
            return False
    for b in plan.get("timeline") or []:
        if isinstance(b, dict) and b.get("type") == "dialogue_clip" and str(b.get("dialogue_start") or "").strip():
            return False
    return True


def keys(env=None):
    env = os.environ if env is None else env
    def group(base, n):
        out = []
        for i in range(1, n + 1):
            v = str(env.get(base if i == 1 else f"{base}_{i}") or "").strip()
            if v: out.append((i, v))
        return out
    return {"gemini": group("GEMINI_API_KEY", MAX_KEYS), "groq": group("GROQ_API_KEY", MAX_KEYS),
            "openrouter": group("OPENROUTER_API_KEY", MAX_KEYS)}


def enabled(env=None):
    if str((os.environ if env is None else env).get("AI_SCENE_FINDER", "1")) == "0":
        return False
    return any(keys(env).values())


def reset():
    _DEAD.clear()
    _COOLDOWN.clear()


# ---------------- text helpers ----------------
def _toks(s):
    return re.sub(r"[^a-z0-9' ]+", " ", str(s or "").lower().replace("\u2019", "'")).split()


def _cover(want, got):
    w, g = _toks(want), _toks(got)
    if not w or not g: return 0.0
    sm = SequenceMatcher(None, w, g, autojunk=False)
    return sum(b.size for b in sm.get_matching_blocks()) / len(w)


def _hms(t):
    t = int(max(0, t)); return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def _clean(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>|\{[^}]*\}", "", str(t))).strip()


def shortlist(cues, start_txt, end_txt, limit=SMALL_CUES_MAX, ctx=12):
    """cue indices of the best-looking regions for the planned lines (whole film), at most 'limit' cues."""
    sc = []
    for i in range(len(cues)):
        txt = " ".join(_clean(c[2]) for c in cues[i:i + 3])
        sc.append((max(_cover(start_txt, txt), _cover(end_txt or start_txt, txt) * 0.9), i))
    keep = set()
    for _s, i in sorted(sc, reverse=True):
        if len(keep) >= limit: break
        keep.update(range(max(0, i - ctx), min(len(cues), i + ctx + 1)))
    return sorted(keep)[:limit]


def prompt(block, cues, idx, cap):
    lines = "\n".join(f"c{i} [{_hms(cues[i][0])}] {_clean(cues[i][2])}" for i in idx)
    return ("You get English subtitle cues of one film, one per line as 'c<cue number> [HH:MM:SS] text', e.g. "
            "'c613 [00:42:56] hello there' is cue number 613. Find the ONE continuous spoken "
            "passage that starts with the planned START line and ends with the planned END line. Wording can differ a "
            "little (fillers, swear words, punctuation, split cues). The planned time may be far off: ignore it if the "
            "words clearly match elsewhere. The passage must be at most %d seconds long. start_cue / end_cue are the cue "
            "NUMBERS written after 'c' (never a time). Answer ONLY with JSON: "
            '{"start_cue": <int>, "end_cue": <int>, "confidence": <0..1>, "montage_sec": [<up to 6 seconds of nearby '
            'action shots of the same character, optional>]}. If it is not in the cues answer {"start_cue": -1, "end_cue": -1}.\n'
            "START: %s\nEND: %s\nPLANNED TIME (hint only): %s\n\nCUES:\n%s"
            % (int(cap), block.get("start", ""), block.get("end") or block.get("start", ""), block.get("approx") or "unknown", lines))


# ---------------- HTTP ----------------
def _http(url, body, headers, timeout=35):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _classify(code, txt):
    low = (txt or "").lower()
    if code in (401,) or "api key not valid" in low or "api_key_invalid" in low or "invalid api key" in low:
        raise KeyBad(str(code))
    if code == 404:
        raise ModelGone("404")      # retired / unknown model: skip it on every key for this run
    if code in (500, 502, 503, 504):
        raise TransientError(str(code))
    if code in (429, 403) or "quota" in low or "rate limit" in low or "resource_exhausted" in low:
        raise LimitHit(str(code))
    if code != 200:
        raise LimitHit(str(code))


def call_gemini(key, model, text, post=None):
    post = post or _http
    body = {"contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 512}}
    code, txt = post(GEMINI_URL.format(model=model), body, {"x-goog-api-key": key})
    _classify(code, txt)
    j = json.loads(txt)
    return "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))


def call_chat(url, key, model, text, post=None):
    post = post or _http
    body = {"model": model, "temperature": 0, "max_tokens": 512, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": "You answer with JSON only."}, {"role": "user", "content": text}]}
    code, txt = post(url, body, {"Authorization": f"Bearer {key}"})
    _classify(code, txt)
    return ((json.loads(txt).get("choices") or [{}])[0].get("message") or {}).get("content") or ""


# ---------------- answer check ----------------
def parse(txt):
    m = re.search(r"\{.*\}", str(txt or ""), re.S)
    if not m: return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def validate(ans, cues, block, cap, idx=None):
    """-> (a1, b2) real cue indices, or None for a missing / made-up / wrong answer."""
    if not isinstance(ans, dict): return None
    try:
        a1, b2 = int(ans.get("start_cue")), int(ans.get("end_cue"))
    except Exception:
        return None
    if a1 < 0 or b2 < a1 or b2 >= len(cues): return None
    if idx is not None and (a1 not in idx or b2 not in idx): return None    # only cues it was shown
    st, en = float(cues[a1][0]), float(cues[b2][1])
    if not (st < en) or en - st < MIN_SPAN or en - st > float(cap) + PAD_SPAN: return None
    if not any(_toks(c[2]) for c in cues[a1:b2 + 1]): return None           # real spoken text in the span
    try:
        conf = float(ans.get("confidence") or 0)
    except Exception:
        conf = 0.0
    if conf >= TRUST_CONF:
        return a1, b2       # BiBi Dec 21: semantic match trusted (plan file may have wrong words); audio still checks the cut
    head = " ".join(_clean(c[2]) for c in cues[a1:min(b2 + 1, a1 + 3)])
    tail = " ".join(_clean(c[2]) for c in cues[max(a1, b2 - 2):b2 + 1])
    if _cover(block.get("start", ""), head) < TEXT_MIN: return None
    if block.get("end") and _cover(block["end"], tail) < TEXT_MIN: return None
    return a1, b2


# ---------------- main ----------------
def _attempts(env):
    k = keys(env)
    yield from gemini_attempts(env)       # key 1 x all models, key 2 x all models, ...
    for prov, models in (("groq", GROQ_MODELS), ("openrouter", OPENROUTER_MODELS)):
        for i, key in k[prov]:
            for mdl in models:
                yield prov, i, key, mdl


def find_span(start_txt, end_txt, cues, cap, approx=None, env=None, post=None):
    """-> {"a1", "b2", "st", "en", "provider", "montage_sec"} for the planned lines in the real cues, or None."""
    if not cues or not str(start_txt or "").strip() or not enabled(env):
        return None
    block = {"start": str(start_txt).strip(), "end": str(end_txt or "").strip(), "approx": approx}
    full = list(range(len(cues))) if len(cues) <= FULL_CUES_MAX else shortlist(cues, block["start"], block["end"], FULL_CUES_MAX)
    small = shortlist(cues, block["start"], block["end"])
    texts, wrong_by, t_end = {}, {}, time.monotonic() + TIME_BUDGET
    for prov, i, key, mdl in _attempts(env):
        if time.monotonic() > t_end:
            log("AI:time"); break
        if wrong_by.get((prov, mdl), 0) >= MAX_ANSWERS:
            continue
        tag = (prov, i, mdl)
        if _is_dead(prov, i, mdl):
            continue
        idx = full if prov == "gemini" else small
        if prov not in texts: texts[prov] = prompt(block, cues, idx, cap)
        try:
            if prov == "gemini":
                out = call_gemini(key, mdl, texts[prov], post)
            else:
                out = call_chat(GROQ_URL if prov == "groq" else OPENROUTER_URL, key, mdl, texts[prov], post)
        except KeyBad:
            _DEAD.add((prov, i, "*")); log(f"AI:{prov[:2]}{i}:key"); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); log(f"AI:{prov[:2]}:gone:{GEMINI_MODELS.index(mdl) if mdl in GEMINI_MODELS else 0}"); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient(tag); log(f"AI:{prov[:2]}{i}:tmp:{type(e).__name__}"); continue
        except LimitHit as e:
            _DEAD.add(tag); log(f"AI:{prov[:2]}{i}:lim:{e}"); continue
        except Exception as e:
            _DEAD.add(tag); log(f"AI:{prov[:2]}{i}:err:{type(e).__name__}"); continue
        ans = parse(out)
        ok = validate(ans, cues, block, cap, set(idx))
        if ok:
            a1, b2 = ok
            mon = []
            for t in (ans.get("montage_sec") or [])[:6]:
                try:
                    t = float(t)
                    if 0 <= t <= float(cues[-1][1]) and not (cues[a1][0] - 2 <= t <= cues[b2][1] + 2): mon.append(round(t, 1))
                except Exception:
                    pass
            log(f"AI:{prov[:2]}{i}:ok")
            return {"a1": a1, "b2": b2, "st": float(cues[a1][0]), "en": float(cues[b2][1]), "provider": prov,
                    "model": mdl, "montage_sec": mon, "start_text": _clean(cues[a1][2]), "end_text": _clean(cues[b2][2])}
        wrong_by[(prov, mdl)] = wrong_by.get((prov, mdl), 0) + 1
        log(f"AI:{prov[:2]}{i}:bad")
    log("AI:none")
    return None


find_dialogue_in_subtitles = find_span     # same finder for real subtitle cues and speech-recognition cues


def rescue_prompt(cues, idx, mood, hint, avoid):
    lines = "\n".join(f"c{i} [{_hms(cues[i][0])}] {_clean(cues[i][2])}" for i in idx)
    av = ", ".join(f"c{a}-c{b}" for a, b in avoid) or "none"
    return ("You get English subtitle cues of one film, one per line as 'c<cue number> [HH:MM:SS] text'. The planned "
            "quote could not be found, so pick the SINGLE strongest, most iconic, cohesive dialogue moment of this film "
            "instead: one continuous exchange of 15 to 22 seconds (usually 5 to 9 cues), mostly one main character speaking, that works on its "
            "own as a short edit with a strong opening line. Prefer something that fits this mood / moment: %s. Planned "
            "(possibly wrong) line: %s. Do NOT use these cue ranges: %s. Never pick opening or end credits, songs or "
            "signs. start_cue / end_cue are the cue NUMBERS after 'c'. Answer ONLY with JSON: "
            '{"start_cue": <int>, "end_cue": <int>, "confidence": <0..1>}\n\nCUES:\n%s' % (mood or "intense", hint or "-", av, lines))


def rescue_span(cues, cap, mood="", hint="", avoid=(), env=None, post=None):
    """BiBi Dec 21 rescue: the planned quote is not in the film (wrong word / wrong scene in the plan file). Ask Gemini
    for the film's strongest cohesive 15-22 s dialogue moment so the edit still renders. Real cues only, sane length,
    not overlapping 'avoid' cue ranges; the cut is still checked by the clip's own audio in build2. -> dict or None."""
    if not cues or not keys(env)["gemini"] or str((os.environ if env is None else env).get("AI_RESCUE", "1")) == "0":
        return None
    avoid = [(int(a), int(b)) for a, b in avoid]
    lo_t, hi_t = float(cues[0][0]) + 120.0, float(cues[-1][1]) - 240.0      # keep out of the opening and the credits
    idx = [i for i in range(len(cues)) if lo_t <= cues[i][0] <= hi_t] or list(range(len(cues)))
    idx = idx[:FULL_CUES_MAX]
    text = rescue_prompt(cues, idx, mood, hint, avoid)
    post = post or _http
    wrong_by, t_end, ok_idx = {}, time.monotonic() + TIME_BUDGET, set(idx)
    for prov, i, key, mdl in gemini_attempts(env):
        if time.monotonic() > t_end: break
        if wrong_by.get((prov, mdl), 0) >= MAX_ANSWERS:
            continue
        tag = (prov, i, mdl)
        if _is_dead(prov, i, mdl):
            continue
        try:
            out = call_gemini(key, mdl, text, post)
        except KeyBad:
            _DEAD.add((prov, i, "*")); log(f"AI:rescue:ge{i}:key"); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient(tag); log(f"AI:rescue:ge{i}:tmp:{type(e).__name__}"); continue
        except Exception as e:
            _DEAD.add(tag); log(f"AI:rescue:ge{i}:x:{type(e).__name__}"); continue
        ans = parse(out)
        try:
            a1, b2 = int(ans.get("start_cue")), int(ans.get("end_cue"))
            st = float(cues[a1][0])
            # models like longer scenes: keep the opening of their pick, cut at the last cue that ends within the limit
            while b2 > a1 and float(cues[b2][1]) - st > min(RESCUE_MAX, float(cap) + PAD_SPAN): b2 -= 1
            en = float(cues[b2][1])
            good = (a1 in ok_idx and b2 in ok_idx and a1 <= b2 and RESCUE_MIN <= en - st <= min(RESCUE_MAX, float(cap) + PAD_SPAN)
                    and any(_toks(c[2]) for c in cues[a1:b2 + 1]) and not any(a1 <= b and b2 >= a for a, b in avoid))
        except Exception:
            good = False
        if good:
            log(f"AI:rescue:ge{i}:ok")
            return {"a1": a1, "b2": b2, "st": st, "en": en, "provider": "gemini", "model": mdl, "rescue": True,
                    "montage_sec": [], "start_text": _clean(cues[a1][2]), "end_text": _clean(cues[b2][2])}
        wrong_by[(prov, mdl)] = wrong_by.get((prov, mdl), 0) + 1
        log(f"AI:rescue:ge{i}:bad")
    log("AI:rescue:none")
    return None


# ---------------- vision shot check (montage / scene-only shots) ----------------
WATERMARK_NOTE = ("A small corner watermark or channel logo that sits in the same spot on every frame is part of the file: IGNORE it, it is never a reason to reject. ")
VISION_MAX = 16             # candidate shots on one contact sheet = ONE vision call per video
VISION_BUDGET = 150.0       # seconds for the whole vision step; then the local shot picker carries on
VISION_MAX_ANSWERS = 2


def gemini_attempts(env=None):
    """Gemini (key, model) order used by BOTH the subtitle finder and the vision check:
    key 1 x every model in GEMINI_MODELS order, then key 2 x every model, ... up to key 15."""
    for i, key in keys(env)["gemini"]:
        for mdl in GEMINI_MODELS:
            yield "gemini", i, key, mdl


REF_TAG = "REF"


def make_contact_sheet(frames, out, cell=(320, 180), cols=4, quality=68, ref_frame=None):
    """frames: [(label, jpeg path)] -> one labelled JPEG grid ('#0', '#1', ...) at out. Returns out.
    ref_frame: optional jpeg of the main speaking character (from the edit's own dialogue clip). It goes FIRST with a
    blue 'REF' tag; it is only a reference, never a candidate."""
    from PIL import Image, ImageDraw, ImageFont
    frames = list(frames)
    if ref_frame and os.path.exists(ref_frame):
        frames = [(REF_TAG, ref_frame)] + frames
    n = len(frames); cols = max(1, min(cols, n)); rows = (n + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell[0], rows * cell[1]), (30, 30, 30))
    try:
        font = ImageFont.load_default(size=26)
    except TypeError:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(sheet)
    for pos, (label, path) in enumerate(frames):
        x0, y0 = (pos % cols) * cell[0], (pos // cols) * cell[1]
        try:
            im = Image.open(path).convert("RGB"); im.thumbnail(cell)
            sheet.paste(im, (x0 + (cell[0] - im.width) // 2, y0 + (cell[1] - im.height) // 2))
        except Exception:
            pass
        ref = label == REF_TAG
        tag = REF_TAG if ref else f"#{label}"
        if ref:
            d.rectangle((x0, y0, x0 + cell[0] - 1, y0 + cell[1] - 1), outline=(30, 120, 255), width=4)
        d.rectangle((x0 + 4, y0 + 4, x0 + 14 + 17 * len(tag), y0 + 38), fill=(30, 120, 255) if ref else (255, 214, 0))
        d.text((x0 + 9, y0 + 7), tag, fill=(255, 255, 255) if ref else (0, 0, 0), font=font)
    sheet.save(out, "JPEG", quality=quality, optimize=True)
    return out


CREDITS_RULE = ("ANY form of end or opening credits — plain white-on-black or black-on-white scrolling/static credits, "
                "colourful / stylized / illustrated / drawn / animated credit sequences, OR cast/crew credits and names "
                "overlaid directly on live-action footage (e.g. 'Directed by', 'Starring', 'Produced by', actor/crew "
                "text over moving scenes), as well as any title card, studio or channel logo, burned-in subtitles, or "
                "large on-screen credit text")

MUNDANE_BROLL = ("boring filler / empty B-roll with no compelling person or action in it: running water, a tap / faucet / "
                 "sink, empty rain, sky, clouds or streets, plain walls, doors, ceilings, floors, empty rooms or corridors, "
                 "or a mundane object / furniture on its own")


def vision_prompt(labels, context, has_ref=False):
    ref = ("The FIRST tile, with a BLUE 'REF' tag and blue border, is NOT a candidate: it is a frame from this edit's "
           "dialogue scene and shows the MAIN character the edit is about. Never put REF in your answer. Rank highest "
           "the candidates that show THIS SAME main character in intense cinematic action, an iconic pose or strong "
           "emotion; then other people in strong dramatic moments of the same story. " if has_ref else "")
    return ("This image is a contact sheet of candidate shots for the montage of a short cinematic film edit. Each "
            "candidate tile is labelled with a yellow tag #<number> in its top-left corner (the tag itself is not part "
            "of the shot). The tiles are mostly the edit plan's OWN chosen shots: keep every tile that is a decent "
            "cinematic shot and reject ONLY genuinely bad / junk ones. %s%s"
            "REJECT a tile if it shows: %s, a black / blank / faded / very blurry frame, an awkward extreme "
            "close-up (a face or object filling the whole tile), or %s. RANK the remaining tiles best first: clean, "
            "sharp, wide or medium cinematic shots of people in action or emotion that fit the mood. Never list a tile "
            "twice. Answer ONLY with JSON: "
            '{"reject": [<numbers>], "ranked": [<numbers>]}. Candidate tiles: %s. Mood / moment: %s'
            % (WATERMARK_NOTE, ref, CREDITS_RULE, MUNDANE_BROLL, ", ".join(f"#{x}" for x in labels),
               context or "intense cinematic montage"))


def parse_vision(ans, labels):
    """-> {"reject": [...], "ranked": [...]} with only real labels, no repeats, rejected never ranked; or None."""
    if not isinstance(ans, dict) or not isinstance(ans.get("reject", []), list) or not isinstance(ans.get("ranked", []), list):
        return None
    ok = set(labels)
    def ints(xs):
        out = []
        for x in xs:
            try:
                v = int(str(x).lstrip("#"))
            except Exception:
                continue
            if v in ok and v not in out: out.append(v)
        return out
    rej = ints(ans.get("reject") or [])
    ranked = [x for x in ints(ans.get("ranked") or []) if x not in rej]
    if not rej and not ranked:
        return None
    ranked += [x for x in labels if x not in rej and x not in ranked]     # unlisted clean tiles keep their order at the end
    return {"reject": rej, "ranked": ranked}


def vet_candidate_clips_with_vision(frames, context="", env=None, post=None, sheet_path=None, ref_frame=None):
    """frames: [(label, jpeg path)] of candidate shots (one small frame each, never video). Builds ONE contact sheet
    and asks Gemini vision once (rotating key 1 model 1..N, key 2 model 1..N, ...). -> {"reject", "ranked", "model"}
    or None (no keys, all limits hit, bad answers, any error) so the local shot picker is used unchanged.
    ref_frame: optional jpeg of the main speaking character, shown as a blue REF tile (never a candidate)."""
    import base64, tempfile
    frames = [(int(l), p) for l, p in frames if p and os.path.exists(p)][:VISION_MAX]
    if len(frames) < 2 or not keys(env)["gemini"] or str((os.environ if env is None else env).get("VISION_VET", "1")) == "0":
        return None
    try:
        out = sheet_path or os.path.join(tempfile.mkdtemp(), "sheet.jpg")
        ref_frame = ref_frame if ref_frame and os.path.exists(ref_frame) else None
        make_contact_sheet(frames, out, ref_frame=ref_frame)
        b64 = base64.b64encode(open(out, "rb").read()).decode()
    except Exception as e:
        log(f"VV:sheet:{type(e).__name__}"); return None
    labels = [l for l, _ in frames]
    body = {"contents": [{"role": "user", "parts": [{"text": vision_prompt(labels, context, bool(ref_frame))},
                                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 400}}
    post = post or _http
    wrong, t_end = 0, time.monotonic() + VISION_BUDGET
    for prov, i, key, mdl in gemini_attempts(env):
        if time.monotonic() > t_end:
            log("VV:time"); break
        if _is_dead(prov, i, mdl):
            continue
        try:
            code, txt = post(GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
            _classify(code, txt)
            j = json.loads(txt)
            raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
        except KeyBad:
            _DEAD.add((prov, i, "*")); log(f"VV:ge{i}:key"); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); log(f"VV:ge:gone:{GEMINI_MODELS.index(mdl)}"); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient((prov, i, mdl)); log(f"VV:ge{i}:tmp:{type(e).__name__}"); continue
        except LimitHit as e:
            _DEAD.add((prov, i, mdl)); log(f"VV:ge{i}:lim:{e}"); continue
        except Exception as e:
            _DEAD.add((prov, i, mdl)); log(f"VV:ge{i}:err:{type(e).__name__}"); continue
        res = parse_vision(parse(raw), labels)
        if res:
            res["model"] = mdl; res["key"] = i
            log(f"VV:ge{i}:ok:{len(res['reject'])}")
            return res
        wrong += 1; log(f"VV:ge{i}:bad")
        if wrong >= VISION_MAX_ANSWERS: break
    log("VV:none")
    return None


# ---------------- post-cut check of one dialogue clip ----------------
CUT_TRIM_MAX = 1.5          # seconds Gemini may move either edge of a cut
CUT_FLAG_CONF = 0.8         # "wrong scene / credits" must be this sure before a retry is tried


def cut_prompt(lines, expected, dur):
    cap = "\n".join(f"[{a:.2f}-{b:.2f}] {t}" for a, b, t in lines) or "(no caption lines)"
    return WATERMARK_NOTE + ("These 4 frames are the START, 33%%, 66%% and END of ONE dialogue clip (%.2f s long) cut for a short film "
            "edit. Below are the caption lines that will be shown, timed in seconds from the clip start, and the planned "
            "moment. Check: (1) the picture is a clean film scene that fits the planned moment / character (no credits, "
            "title cards, logos, black screen, burned-in subtitles); (2) every caption line sits inside 0..%.2f and reads "
            "like real, sensible dialogue; (3) whether the clip should start or end slightly earlier/later so it begins "
            "on the first planned line and ends right after the last one (negative = earlier, at most 1.5 s). Answer ONLY "
            'with JSON: {"ok": true|false, "confidence": <0..1>, "reason": "<short>", "trim_start_delta": <sec>, '
            '"trim_end_delta": <sec>}\nPLANNED: %s\nCAPTIONS:\n%s' % (dur, dur, expected or "-", cap))


def parse_cut(ans):
    if not isinstance(ans, dict) or not isinstance(ans.get("ok"), bool):
        return None
    def num(x):
        try:
            v = float(x or 0)
        except Exception:
            return 0.0
        return max(-CUT_TRIM_MAX, min(CUT_TRIM_MAX, v)) if v == v else 0.0
    try:
        conf = max(0.0, min(1.0, float(ans.get("confidence") or 0)))
    except Exception:
        conf = 0.0
    return {"ok": ans["ok"], "confidence": conf, "reason": str(ans.get("reason") or "")[:80],
            "trim_start_delta": num(ans.get("trim_start_delta")), "trim_end_delta": num(ans.get("trim_end_delta"))}


def verify_dialogue_cut_with_gemini(frames, lines, expected, dur, env=None, post=None, sheet_path=None):
    """ONE small vision call per dialogue clip (4 frames in one strip + the timed caption lines). Same key x model
    rotation as everything else. -> {"ok", "confidence", "reason", "trim_start_delta", "trim_end_delta"} (deltas
    clamped to +-1.5 s) or None (no keys / limits / errors / bad answer: the clip is kept as it is)."""
    import base64, tempfile
    frames = [(int(l), p) for l, p in frames if p and os.path.exists(p)][:4]
    if len(frames) < 2 or not keys(env)["gemini"] or str((os.environ if env is None else env).get("CUT_QA", "1")) == "0":
        return None
    try:
        out = sheet_path or os.path.join(tempfile.mkdtemp(), "cut.jpg")
        make_contact_sheet(frames, out, cell=(320, 180), cols=4)
        b64 = base64.b64encode(open(out, "rb").read()).decode()
    except Exception as e:
        log(f"CQ:sheet:{type(e).__name__}"); return None
    body = {"contents": [{"role": "user", "parts": [{"text": cut_prompt(lines, expected, float(dur))},
                                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 300}}
    post = post or _http
    wrong, t_end = 0, time.monotonic() + VISION_BUDGET
    for prov, i, key, mdl in gemini_attempts(env):
        if time.monotonic() > t_end: break
        if _is_dead(prov, i, mdl):
            continue
        try:
            code, txt = post(GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
            _classify(code, txt)
            j = json.loads(txt)
            raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
        except KeyBad:
            _DEAD.add((prov, i, "*")); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient((prov, i, mdl)); log(f"CQ:ge{i}:tmp:{type(e).__name__}"); continue
        except Exception as e:
            _DEAD.add((prov, i, mdl)); log(f"CQ:ge{i}:x:{type(e).__name__}"); continue
        res = parse_cut(parse(raw))
        if res:
            res["model"] = mdl
            log(f"CQ:ge{i}:{'ok' if res['ok'] else 'flag'}")
            return res
        wrong += 1
        if wrong >= VISION_MAX_ANSWERS: break
    log("CQ:none")
    return None


# ---------------- whole-edit pre-join & post-render Gemini vision review ----------------
REVIEW_MAX_TILES = 28       # dialogue + montage + replacement tiles on one contact sheet


def make_shot_strip(paths, out, cell=(360, 180), quality=75):
    """Combine 1..3 frames (start / mid / end of one shot) side-by-side into one JPEG so vision sees the full shot."""
    from PIL import Image
    valid = [p for p in (paths or []) if p and os.path.exists(p)]
    if not valid:
        return None
    if len(valid) == 1:
        im = Image.open(valid[0]).convert("RGB")
        im.thumbnail(cell)
        im.save(out, "JPEG", quality=quality, optimize=True)
        return out
    w, h = cell
    n = min(3, len(valid))
    pw = max(1, (w - 2 * (n - 1)) // n)
    strip = Image.new("RGB", (w, h), (20, 20, 20))
    for i, p in enumerate(valid[:n]):
        try:
            im = Image.open(p).convert("RGB")
            im = im.resize((pw, h))
            strip.paste(im, (i * (pw + 2), 0))
        except Exception:
            pass
    strip.save(out, "JPEG", quality=quality, optimize=True)
    return out


def make_tagged_sheet(items, out, cell=(360, 180), cols=4, quality=68):
    """items: [(tag_str, jpeg_path)] where tag_str starts with D (blue dialogue), M (yellow montage),
    or R (green replacement). Builds one labelled contact sheet JPEG at out."""
    from PIL import Image, ImageDraw, ImageFont
    items = [(str(tag), p) for tag, p in (items or []) if p and os.path.exists(p)][:REVIEW_MAX_TILES]
    if not items:
        return None
    n = len(items); cols = max(1, min(cols, n)); rows = (n + cols - 1) // cols
    sheet = Image.new("RGB", (cols * cell[0], rows * cell[1]), (28, 28, 28))
    try:
        font = ImageFont.load_default(size=24)
    except TypeError:
        font = ImageFont.load_default()
    d = ImageDraw.Draw(sheet)
    for pos, (tag, path) in enumerate(items):
        x0, y0 = (pos % cols) * cell[0], (pos // cols) * cell[1]
        try:
            im = Image.open(path).convert("RGB"); im.thumbnail(cell)
            sheet.paste(im, (x0 + (cell[0] - im.width) // 2, y0 + (cell[1] - im.height) // 2))
        except Exception:
            pass
        if tag.startswith("D") or tag == REF_TAG:
            bg, fg = (30, 120, 255), (255, 255, 255)
        elif tag.startswith("R"):
            bg, fg = (45, 195, 95), (0, 0, 0)
        else:
            bg, fg = (255, 214, 0), (0, 0, 0)
        d.rectangle((x0 + 3, y0 + 3, x0 + 13 + 15 * len(tag), y0 + 34), fill=bg)
        d.text((x0 + 8, y0 + 6), tag, fill=fg, font=font)
    sheet.save(out, "JPEG", quality=quality, optimize=True)
    return out


def _parse_int_tag(val, prefixes=("#", "M", "m", "R", "r", "D", "d")):
    s = str(val).strip()
    for pr in prefixes:
        if s.startswith(pr):
            s = s[len(pr):].strip()
    try:
        return int(s)
    except Exception:
        return None


def review_edit_prompt(d_ids, m_ids, r_ids, plan_summary):
    return (
        "This contact sheet shows a short film edit right after all clips are cut and BEFORE they are joined. "
        "Each tile has a coloured tag in its top-left corner (the tag is not part of the video):\n"
        "- BLUE tags D0, D1, ... are the cut DIALOGUE scenes showing the story and main character.\n"
        "- YELLOW tags M0, M1, ... are the cut MONTAGE shots (each tile shows start/mid/end frames of that shot side by side).\n"
        "- GREEN tags R0, R1, ... are candidate REPLACEMENT shots from the same scene / source.\n"
        "%s"
        "TASK:\n"
        "1. Check whether the dialogue + montage overall follow the plan (follows_plan: true/false).\n"
        "2. Inspect EVERY part of EVERY montage tile M# (start, middle AND end sub-frames). Flag an M# in bad_montage if ANY "
        "sub-frame shows: %s, a black / blank / faded / very blurry frame, a visual glitch, an awkward extreme close-up, "
        "or %s.\n"
        "3. Inspect EVERY replacement tile R# with the SAME strict rule. List ALL clean, non-credit, sharp R# tiles that match "
        "the edit's character / scene in clean_replacements (best first). NEVER include an R# that shows credits of any kind "
        "(including colourful/stylized credits or credits over live footage), text, logos, or blank/blurry frames.\n"
        "4. For each M# in bad_montage, assign a distinct clean R# in replacements (mapping M number string -> R number int).\n"
        "Answer ONLY with JSON: "
        '{"follows_plan": true|false, "bad_montage": [<M ints>], "replacements": {"<M int>": <R int>}, '
        '"clean_replacements": [<R ints best first>]}\n'
        "Dialogue tiles: %s. Montage tiles: %s. Replacement tiles: %s. Plan summary: %s"
        % (WATERMARK_NOTE, CREDITS_RULE, MUNDANE_BROLL,
           ", ".join(f"D{x}" for x in d_ids) or "none",
           ", ".join(f"M{x}" for x in m_ids),
           ", ".join(f"R{x}" for x in r_ids) or "none",
           plan_summary or "cinematic edit")
    )


def parse_edit_review(ans, m_ids, r_ids):
    """-> {"follows_plan", "bad_montage", "replacements", "clean_replacements"} or None."""
    if not isinstance(ans, dict):
        return None
    if not isinstance(ans.get("bad_montage", []), list):
        return None
    ok_m, ok_r = set(m_ids), set(r_ids)
    bad = []
    for x in ans.get("bad_montage") or []:
        v = _parse_int_tag(x)
        if v in ok_m and v not in bad:
            bad.append(v)
    clean_r = []
    raw_clean = ans.get("clean_replacements")
    if isinstance(raw_clean, list):
        for x in raw_clean:
            v = _parse_int_tag(x)
            if v in ok_r and v not in clean_r:
                clean_r.append(v)
    reps = {}
    raw_reps = ans.get("replacements")
    if isinstance(raw_reps, dict):
        for k, val in raw_reps.items():
            mi = _parse_int_tag(k)
            ri = _parse_int_tag(val)
            if mi in bad and ri in ok_r and (not clean_r or ri in clean_r):
                reps[mi] = ri
                if ri not in clean_r:
                    clean_r.append(ri)
    follows = bool(ans.get("follows_plan", True))
    return {"follows_plan": follows, "bad_montage": bad, "replacements": reps, "clean_replacements": clean_r}


def review_edit_with_vision(dialogue_frames, montage_frames, replacement_frames, plan_summary="",
                            env=None, post=None, sheet_path=None):
    """Pre-join Gemini vision check of all cut dialogue + montage shots plus replacement candidates.
    -> {"follows_plan", "bad_montage", "replacements", "clean_replacements", "model", "key"} or None."""
    import base64, tempfile
    d_fr = [(int(i), p) for i, p in (dialogue_frames or []) if p and os.path.exists(p)]
    m_fr = [(int(i), p) for i, p in (montage_frames or []) if p and os.path.exists(p)]
    r_fr = [(int(i), p) for i, p in (replacement_frames or []) if p and os.path.exists(p)]
    if not m_fr or not keys(env)["gemini"] or str((os.environ if env is None else env).get("VISION_VET", "1")) == "0":
        return None
    items = ([(f"D{i}", p) for i, p in d_fr]
             + [(f"M{i}", p) for i, p in m_fr]
             + [(f"R{i}", p) for i, p in r_fr])[:REVIEW_MAX_TILES]
    d_ids = [int(t[1:]) for t, _ in items if t.startswith("D")]
    m_ids = [int(t[1:]) for t, _ in items if t.startswith("M")]
    r_ids = [int(t[1:]) for t, _ in items if t.startswith("R")]
    if not m_ids:
        return None
    try:
        out = sheet_path or os.path.join(tempfile.mkdtemp(), "review_sheet.jpg")
        make_tagged_sheet(items, out, cell=(360, 180), cols=4)
        b64 = base64.b64encode(open(out, "rb").read()).decode()
    except Exception as e:
        log(f"ER:sheet:{type(e).__name__}"); return None
    body = {"contents": [{"role": "user", "parts": [{"text": review_edit_prompt(d_ids, m_ids, r_ids, plan_summary)},
                                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 500}}
    post = post or _http
    wrong, t_end = 0, time.monotonic() + VISION_BUDGET
    for prov, i, key, mdl in gemini_attempts(env):
        if time.monotonic() > t_end:
            log("ER:time"); break
        if _is_dead(prov, i, mdl):
            continue
        try:
            code, txt = post(GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
            _classify(code, txt)
            j = json.loads(txt)
            raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
        except KeyBad:
            _DEAD.add((prov, i, "*")); log(f"ER:ge{i}:key"); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); log(f"ER:ge:gone:{GEMINI_MODELS.index(mdl)}"); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient((prov, i, mdl)); log(f"ER:ge{i}:tmp:{type(e).__name__}"); continue
        except LimitHit as e:
            _DEAD.add((prov, i, mdl)); log(f"ER:ge{i}:lim:{e}"); continue
        except Exception as e:
            _DEAD.add((prov, i, mdl)); log(f"ER:ge{i}:err:{type(e).__name__}"); continue
        res = parse_edit_review(parse(raw), m_ids, r_ids)
        if res is not None:
            res["model"] = mdl; res["key"] = i
            log(f"ER:ge{i}:ok:{len(res['bad_montage'])}")
            return res
        wrong += 1; log(f"ER:ge{i}:bad")
        if wrong >= VISION_MAX_ANSWERS: break
    log("ER:none")
    return None


def final_video_prompt(d_ids, m_ids, plan_summary):
    return (
        "This contact sheet shows frames sampled from the FINAL RENDERED short film edit video.\n"
        "- BLUE tags D0, D1, ... are frames from the DIALOGUE section.\n"
        "- YELLOW tags M0, M1, ... are the rendered MONTAGE beats (each tile shows start/mid/end frames of that beat side by side).\n"
        "%s"
        "TASK:\n"
        "1. Check whether the rendered edit follows the plan (follows_plan: true/false).\n"
        "2. Inspect EVERY sub-frame of EVERY rendered montage tile M# (start, middle AND end). Flag an M# in bad_montage if "
        "ANY sub-frame shows: %s, a black / blank / faded / very blurry frame, a visual glitch, or a broken frame.\n"
        "Set ok=true ONLY when bad_montage is empty.\n"
        'Answer ONLY with JSON: {"ok": true|false, "follows_plan": true|false, "bad_montage": [<M ints>]}\n'
        "Dialogue tiles: %s. Montage tiles: %s. Plan summary: %s"
        % (WATERMARK_NOTE, CREDITS_RULE,
           ", ".join(f"D{x}" for x in d_ids) or "none",
           ", ".join(f"M{x}" for x in m_ids),
           plan_summary or "cinematic edit")
    )


def parse_final_video(ans, m_ids):
    """-> {"ok", "follows_plan", "bad_montage"} or None."""
    if not isinstance(ans, dict) or not isinstance(ans.get("bad_montage", []), list):
        return None
    ok_m = set(m_ids)
    bad = []
    for x in ans.get("bad_montage") or []:
        v = _parse_int_tag(x)
        if v in ok_m and v not in bad:
            bad.append(v)
    follows = bool(ans.get("follows_plan", True))
    ok = bool(ans.get("ok", not bad)) and not bad
    return {"ok": ok, "follows_plan": follows, "bad_montage": bad}


def verify_final_video_with_vision(dialogue_frames, montage_frames, plan_summary="",
                                   env=None, post=None, sheet_path=None):
    """Post-render Gemini vision verification of the rendered final MP4 (dialogue + every montage beat).
    -> {"ok", "follows_plan", "bad_montage", "model", "key"} or None."""
    import base64, tempfile
    d_fr = [(int(i), p) for i, p in (dialogue_frames or []) if p and os.path.exists(p)]
    m_fr = [(int(i), p) for i, p in (montage_frames or []) if p and os.path.exists(p)]
    if not m_fr or not keys(env)["gemini"] or str((os.environ if env is None else env).get("VISION_VET", "1")) == "0":
        return None
    items = ([(f"D{i}", p) for i, p in d_fr] + [(f"M{i}", p) for i, p in m_fr])[:REVIEW_MAX_TILES]
    d_ids = [int(t[1:]) for t, _ in items if t.startswith("D")]
    m_ids = [int(t[1:]) for t, _ in items if t.startswith("M")]
    if not m_ids:
        return None
    try:
        out = sheet_path or os.path.join(tempfile.mkdtemp(), "final_sheet.jpg")
        make_tagged_sheet(items, out, cell=(360, 180), cols=4)
        b64 = base64.b64encode(open(out, "rb").read()).decode()
    except Exception as e:
        log(f"FV:sheet:{type(e).__name__}"); return None
    body = {"contents": [{"role": "user", "parts": [{"text": final_video_prompt(d_ids, m_ids, plan_summary)},
                                                    {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 300}}
    post = post or _http
    wrong, t_end = 0, time.monotonic() + VISION_BUDGET
    for prov, i, key, mdl in gemini_attempts(env):
        if time.monotonic() > t_end:
            log("FV:time"); break
        if _is_dead(prov, i, mdl):
            continue
        try:
            code, txt = post(GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
            _classify(code, txt)
            j = json.loads(txt)
            raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
        except KeyBad:
            _DEAD.add((prov, i, "*")); log(f"FV:ge{i}:key"); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); log(f"FV:ge:gone:{GEMINI_MODELS.index(mdl)}"); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError) as e:
            _mark_transient((prov, i, mdl)); log(f"FV:ge{i}:tmp:{type(e).__name__}"); continue
        except LimitHit as e:
            _DEAD.add((prov, i, mdl)); log(f"FV:ge{i}:lim:{e}"); continue
        except Exception as e:
            _DEAD.add((prov, i, mdl)); log(f"FV:ge{i}:err:{type(e).__name__}"); continue
        res = parse_final_video(parse(raw), m_ids)
        if res is not None:
            res["model"] = mdl; res["key"] = i
            log(f"FV:ge{i}:{'ok' if res['ok'] else 'bad:' + str(len(res['bad_montage']))}")
            return res
        wrong += 1; log(f"FV:ge{i}:bad")
        if wrong >= VISION_MAX_ANSWERS: break
    log("FV:none")
    return None


# ---------------- footage guard classification (BiBi Dec 24) ----------------
FOOTAGE_BAD_LABELS = ("logo", "intro", "trailer", "credits", "title_card")
FOOTAGE_MIN_CONF = 0.7


def footage_guard_prompt(tags):
    return (
        "Each tile is a strip of frames (start / middle / end) from ONE beat of a short video edit.\n"
        "- Tags D0, D1, ... are beats of the DIALOGUE part. Tags M0, M1, ... are MONTAGE beats.\n"
        + WATERMARK_NOTE +
        "The edit's own small captions at the bottom of the picture are also part of the edit: IGNORE them.\n"
        "For EVERY tile decide what the SOURCE FOOTAGE shows and give exactly one label:\n"
        "- scene: a normal story scene (dark, night, moody, snowy, foggy or quiet scenes are still 'scene'; "
        "signs, screens or writing that belong inside the story world are still 'scene').\n"
        "- logo: a studio / production company / distributor logo, ident or logo animation (colourful logos included).\n"
        "- intro: an opening title sequence, opening credits, title sequence, or an anime / series opening (OP) or ending (ED) sequence.\n"
        "- trailer: footage or cards from a trailer / teaser / preview ('coming soon', rating cards, 'in cinemas').\n"
        "- credits: end credits or cast/crew names, plain OR colourful / stylized / illustrated, scrolling or static, "
        "including credits drawn over live footage.\n"
        "- title_card: a title card, chapter card, episode title card or text-only card that is not part of a story scene.\n"
        "Only use a non-scene label when you are sure; if unsure, answer 'scene'.\n"
        'Answer ONLY with JSON: {"tiles": {"<tag>": {"label": "scene|logo|intro|trailer|credits|title_card", "confidence": 0.0-1.0}}}\n'
        "Tiles: %s" % (", ".join(tags) or "none")
    )


def parse_footage_guard(ans, tags):
    """-> {tag: {"label", "confidence", "bad"}} for the tags present in the answer, or None."""
    if not isinstance(ans, dict):
        return None
    tiles = ans.get("tiles")
    if not isinstance(tiles, dict):
        return None
    ok = set(tags)
    out = {}
    for k, v in tiles.items():
        tag = str(k).strip().upper()
        if tag not in ok or not isinstance(v, dict):
            continue
        lab = str(v.get("label") or "scene").strip().lower().replace(" ", "_").replace("-", "_")
        try:
            conf = float(v.get("confidence", 1.0))
        except Exception:
            conf = 1.0
        out[tag] = {"label": lab, "confidence": conf,
                    "bad": lab in FOOTAGE_BAD_LABELS and conf >= FOOTAGE_MIN_CONF}
    return out or None


def classify_footage_with_vision(items, env=None, post=None, sheet_path=None):
    """items: [(tag, strip_jpeg)]. Gemini vision labels every beat of the final render (dialogue + montage).
    Keys/models rotate like the other vision checks. -> {tag: {...}} or None when no answer (caller uses heuristics)."""
    import base64, tempfile
    items = [(str(t).upper(), p) for t, p in (items or []) if p and os.path.exists(p)]
    if not items or not keys(env)["gemini"] or str((os.environ if env is None else env).get("VISION_VET", "1")) == "0":
        return None
    post = post or _http
    result, model_used = {}, None
    for c0 in range(0, len(items), REVIEW_MAX_TILES):
        chunk = items[c0:c0 + REVIEW_MAX_TILES]
        tags = [t for t, _ in chunk]
        try:
            out = sheet_path or os.path.join(tempfile.mkdtemp(), "guard_sheet.jpg")
            make_tagged_sheet(chunk, out, cell=(360, 180), cols=4)
            b64 = base64.b64encode(open(out, "rb").read()).decode()
        except Exception as e:
            log(f"CG:sheet:{type(e).__name__}"); return result or None
        body = {"contents": [{"role": "user", "parts": [{"text": footage_guard_prompt(tags)},
                                                        {"inline_data": {"mime_type": "image/jpeg", "data": b64}}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 1200}}
        got, wrong, t_end = None, 0, time.monotonic() + VISION_BUDGET
        for prov, i, key, mdl in gemini_attempts(env):
            if time.monotonic() > t_end:
                log("CG:time"); break
            if _is_dead(prov, i, mdl):
                continue
            try:
                code, txt = post(GEMINI_URL.format(model=mdl), body, {"x-goog-api-key": key})
                _classify(code, txt)
                j = json.loads(txt)
                raw = "".join(p.get("text", "") for p in (((j.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []))
            except KeyBad:
                _DEAD.add((prov, i, "*")); continue
            except ModelGone:
                _DEAD.add((prov, "*", mdl)); continue
            except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError):
                _mark_transient((prov, i, mdl)); continue
            except LimitHit:
                _DEAD.add((prov, i, mdl)); continue
            except Exception as e:
                _DEAD.add((prov, i, mdl)); log(f"CG:ge{i}:err:{type(e).__name__}"); continue
            got = parse_footage_guard(parse(raw), tags)
            if got is not None:
                model_used = mdl; break
            wrong += 1
            if wrong >= VISION_MAX_ANSWERS: break
        if got is None:
            return result or None
        result.update(got)
    if result:
        result["_model"] = model_used
    return result or None


def planned_line_prompt(items, scenes):
    sc = "\n".join(f"S{n}: starts \"{s.get('start', '')}\" ends \"{s.get('end', '')}\"" for n, s in enumerate(scenes))
    it = "\n".join(
        f"{t}: edit position {p.get('pos', '?')}; neighbouring subtitle lines before: \"{p.get('before', '')}\"; "
        f"after: \"{p.get('after', '')}\"; words shown/heard in this cut: \"{p.get('caps', '')}\""
        + (f"; position guess (may be off by a line): \"{p.get('guess')}\"" if p.get("guess") else "")
        + (f"; source subtitles at this cut's own source time: \"{p.get('src_near')}\"" if p.get("src_near") else "")
        for t, p in items)
    return ("An edit is copied from a reference. Each listed cut should show one planned dialogue, but the cut landed on "
            "credits / an intro / a logo, so its own captions are not the dialogue. Using the planned dialogue scenes and the "
            "subtitle lines of the neighbouring cuts, tell which planned dialogue line is spoken at the START of each cut.\n"
            f"Planned dialogue scenes:\n{sc}\n\nCuts:\n{it}\n\n"
            "Answer JSON only: {\"lines\": {\"<cut id>\": {\"scene\": <scene number>, \"line\": \"<the subtitle line spoken "
            "at the start of that cut, copied from the neighbouring subtitle lines when possible>\"}}}")


def identify_planned_lines(items, scenes, env=None, post=None):
    """items: [(tag, {"pos", "before", "after", "caps"})]; scenes: [{"start", "end"}].
    Gemini says which planned line each bad exact-copy cut should show. -> {tag: {"scene", "line"}} or None."""
    items = [(str(t).upper(), p) for t, p in (items or [])]
    if not items or not scenes or not any(keys(env).values()):
        return None
    post = post or _http
    text = planned_line_prompt(items, scenes)
    t_end = time.monotonic() + 60.0
    for prov, i, key, mdl in _attempts(env):      # Gemini, then Groq, then OpenRouter
        if time.monotonic() > t_end:
            break
        if _is_dead(prov, i, mdl):
            continue
        try:
            if prov == "gemini":
                raw = call_gemini(key, mdl, text, post=post)
            else:
                raw = call_chat(GROQ_URL if prov == "groq" else OPENROUTER_URL, key, mdl, text, post=post)
        except KeyBad:
            _DEAD.add((prov, i, "*")); continue
        except ModelGone:
            _DEAD.add((prov, "*", mdl)); continue
        except (TransientError, TimeoutError, ConnectionError, urllib.error.URLError, OSError):
            _mark_transient((prov, i, mdl)); continue
        except LimitHit:
            _DEAD.add((prov, i, mdl)); continue
        except Exception as e:
            _DEAD.add((prov, i, mdl)); log(f"CG:pl:{type(e).__name__}"); continue
        ans = parse(raw)
        lines = ans.get("lines") if isinstance(ans, dict) else None
        if not isinstance(lines, dict):
            continue
        out = {}
        for t, _p in items:
            v = lines.get(t) or lines.get(t.lower())
            if isinstance(v, dict) and str(v.get("line") or "").strip():
                try:
                    si = int(v.get("scene"))
                except Exception:
                    si = None
                out[t] = {"scene": si, "line": str(v.get("line")).strip()}
        if out:
            return out
    return None
