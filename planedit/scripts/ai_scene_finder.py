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
TEXT_MIN = 0.5              # share of the planned start / end words that must be in the chosen cues

_DEAD = set()               # (provider, key index, model) out of quota for this run (in memory = auto-recovery next run)


def log(c):
    print(c, flush=True)


class LimitHit(Exception):
    pass


class KeyBad(Exception):
    pass


class ModelGone(Exception):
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
    if code in (429, 503, 500, 502, 504, 403) or "quota" in low or "rate limit" in low or "resource_exhausted" in low:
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
    head = " ".join(_clean(c[2]) for c in cues[a1:min(b2 + 1, a1 + 3)])
    tail = " ".join(_clean(c[2]) for c in cues[max(a1, b2 - 2):b2 + 1])
    if _cover(block.get("start", ""), head) < TEXT_MIN: return None
    if block.get("end") and _cover(block["end"], tail) < TEXT_MIN: return None
    return a1, b2


# ---------------- main ----------------
def _attempts(env):
    k = keys(env)
    for i, key in k["gemini"]:
        for mdl in GEMINI_MODELS:
            yield "gemini", i, key, mdl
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
    texts, wrong, t_end = {}, 0, time.monotonic() + TIME_BUDGET
    for prov, i, key, mdl in _attempts(env):
        if time.monotonic() > t_end:
            log("AI:time"); break
        tag = (prov, i, mdl)
        if tag in _DEAD or (prov, i, "*") in _DEAD or (prov, "*", mdl) in _DEAD:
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
                    "model": mdl, "montage_sec": mon}
        wrong += 1; log(f"AI:{prov[:2]}{i}:bad")
        if wrong >= MAX_ANSWERS:
            break
    log("AI:none")
    return None
