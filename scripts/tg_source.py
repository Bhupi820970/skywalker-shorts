"""Skywalker Telegram source + automatic dialogue finder.

One run = one title (movie or one anime/series episode):
 1. find the full 1080p English file in Skywalker's OWN private vault channel (never tg-edit-factory channels),
    else ask the filter bot and keep a copy in the vault;
 2. pick the English audio track (dual-audio safe) and confirm it is English with Whisper language detect;
 3. Whisper word-timestamp transcript;
 4. Gemini picks standalone hooky lines and stitches 2-3 lines (any scenes) into setup -> reply -> punchline;
 5. code cuts on word boundaries, rejects silent/clipped/duplicate lines (line bank), renders 1080p clips;
 6. clips + manifest go to the GitHub release `tg-dialogue`; state/line bank committed.
Logs are coded only (public repo)."""
import os, re, sys, json, time, glob, random, asyncio, hashlib, subprocess, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tg_common import log, note, norm, flood
import tg_fetchlib as F

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITLES = os.path.join(ROOT, "config", "tg_titles.json")
STATE = os.path.join(ROOT, "config", "tg_source_state.json")
VAULT_NAME = "Skywalker_Vault"
WORK = os.path.join(ROOT, "tgwork"); os.makedirs(WORK, exist_ok=True)
MAX_EXCHANGES = int(os.environ.get("MAX_EXCHANGES", "6"))

def jload(p, d):
    try: return json.load(open(p))
    except Exception: return d

def sh(cmd, timeout=None):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0: raise RuntimeError(f"{cmd[0]} rc={r.returncode}: {r.stderr[-400:]}")
    return r.stdout

def key_of(t, ep):
    return norm(t["title"]) + (f"|s{int(t.get('season') or 1)}e{int(ep)}" if ep is not None else f"|{t.get('year','')}")

def pick_title(state):
    want = os.environ.get("ONLY_TITLE", "").strip().lower()
    cat = jload(TITLES, {"titles": []})["titles"]
    random.shuffle(cat); cat.sort(key=lambda t: -int(t.get("priority", 0)))
    for t in cat:
        if want and want not in t["title"].lower(): continue
        eps = t.get("episodes") if t.get("type") != "movie" else [None]
        for ep in (eps or [None]):
            k = key_of(t, ep)
            if k in state["done"] or state["fail"].get(k, 0) >= 2: continue
            return t, ep, k
    return None, None, None

# ---------------- Telegram ----------------
async def tg():
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    import logging; logging.disable(logging.CRITICAL)
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized(): log("E:auth"); raise RuntimeError("tg auth")
    return c

async def own_vault(c):
    from telethon import functions
    async for d in c.iter_dialogs():
        if d.is_channel and d.name == VAULT_NAME: return d.entity
    r = await flood(lambda: c(functions.channels.CreateChannelRequest(title=VAULT_NAME, about="Skywalker private source vault", broadcast=True)))
    log("V:created"); return r.chats[0]

async def fetch_file(t, ep, state):
    plan = {"title": t["title"], "year": t.get("year"), "season": t.get("season") or 1,
            "content_type": "movie" if t.get("type") == "movie" else "series", "search_queries": t.get("search_queries") or []}
    c = await tg(); vault = await own_vault(c)
    st = state.setdefault("tg", {}); today = time.strftime("%Y-%m-%d")
    if st.get("day") != today: st.update(day=today, dms=0, joins=0)
    st.setdefault("vault_index", {}); st.setdefault("vault_eng_ids", [])
    st["vault_ver"] = 2; st.pop("_hit_cap", None)
    mid, k = await F.from_vault(c, vault, plan, ep, st)
    if mid: log("V:hit")
    else:
        log("V:miss"); mid = await F.from_bot(c, vault, plan, ep, st)
        if mid:
            st["vault_index"][k] = mid; st["vault_eng_ids"] = sorted(set(st["vault_eng_ids"]) | {mid})[-1000:]
    st.pop("_hit_cap", None)
    if not mid: await c.disconnect(); return None
    m = await c.get_messages(vault, ids=mid)
    path = os.path.join(WORK, "src" + os.path.splitext(F.vinfo(m)["name"] or "x.mkv")[1][:5])
    log("D:start"); await m.download_media(file=path); log("D:ok")
    await c.disconnect(); return path

# ---------------- media checks ----------------
def probe(path):
    return json.loads(sh(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]))

def english_track(info):
    auds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    if not auds: return None, []
    def tag(s): return ((s.get("tags") or {}).get("language", "") + " " + (s.get("tags") or {}).get("title", "")).lower()
    eng = [i for i, s in enumerate(auds) if re.search(r"\b(eng|en|english)\b", tag(s))]
    order = eng + [i for i in range(len(auds)) if i not in eng and not re.search(r"\b(hin|hindi|tam|tel|mal|kan|ben|urd|jpn|japanese|kor|spa|fre|ger|ita|rus|chi)\b", tag(s := auds[i]))]
    return order, auds

def extract_wav(path, ai, out, start=0, dur=None):
    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-i", path]
    if dur: cmd += ["-t", str(dur)]
    sh(cmd + ["-map", f"0:a:{ai}", "-ac", "1", "-ar", "16000", out])

# ---------------- Whisper ----------------
_model = None
def model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    return _model

def is_english(path, ai, dur):
    probe_wav = os.path.join(WORK, f"lang{ai}.wav")
    extract_wav(path, ai, probe_wav, start=max(60, dur * 0.3), dur=60)
    _, inf = model().transcribe(probe_wav, beam_size=1, without_timestamps=True)
    note(lang=inf.language, p=round(inf.language_probability, 2))
    return inf.language == "en" and inf.language_probability >= 0.7

def transcribe(wav):
    segs, _ = model().transcribe(wav, language="en", beam_size=5, word_timestamps=True, vad_filter=True,
                                 vad_parameters={"min_silence_duration_ms": 400}, condition_on_previous_text=False)
    out = []
    for s in segs:
        ws = [{"w": w.word, "s": round(w.start, 3), "e": round(w.end, 3), "p": round(w.probability, 3)} for w in (s.words or [])]
        if ws: out.append({"i": len(out), "s": ws[0]["s"], "e": ws[-1]["e"], "t": s.text.strip(), "words": ws,
                           "conf": round(sum(w["p"] for w in ws) / len(ws), 3)})
    return out

# ---------------- Gemini ----------------
def gemini(prompt):
    keys = [os.environ[k] for k in sorted(os.environ) if re.fullmatch(r"GEMINI_API_KEY(_\d+)?", k) and os.environ[k]]
    random.shuffle(keys)
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"}}).encode()
    for model_name in ("gemini-2.5-flash", "gemini-2.0-flash"):
        for k in keys:
            try:
                req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={k}",
                                             data=body, headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=180) as r:
                    d = json.loads(r.read())
                return json.loads(d["candidates"][0]["content"]["parts"][0]["text"])
            except Exception as e:
                log("G:x"); note(gem_err=str(e)[:200]); time.sleep(3)
    raise RuntimeError("gemini failed")

PROMPT = """You are picking dialogue for viral YouTube Shorts from the full English transcript of "{title}".
Segments are listed as [id] start-end: text. Pick up to {n} EXCHANGES. Each exchange = 2 or 3 segment ids, in the
order they should play, forming a tiny standalone story: setup -> reply -> punchline (or one iconic line + reaction).
Lines MAY come from different scenes/times of the film if they connect naturally and make sense together.
Rules:
- Prefer famous/iconic quotes of this title (what fans quote online), threats, comebacks, emotional or funny punchlines.
- Each chosen segment must be a COMPLETE sentence or thought (no cut-off words), 1.5-12 s long, clearly spoken.
- Whole exchange 6-28 s. Must make sense to someone who never saw the film. No narration, no songs, no background chatter.
- Never reuse a segment id across exchanges. Skip anything in this banned list of already-used lines: {banned}
Return JSON: {{"exchanges":[{{"ids":[..],"hook":"<=6 word on-screen hook in English","why":"short","score":1-10}}]}}
Transcript:
{lines}"""

def pick_exchanges(title, segs, bank):
    lines = "\n".join(f"[{s['i']}] {s['s']:.1f}-{s['e']:.1f}: {s['t']}" for s in segs if s["t"])
    banned = json.dumps(list(bank)[-150:])
    res = gemini(PROMPT.format(title=title, n=MAX_EXCHANGES + 4, banned=banned, lines=lines[:900000]))
    ex = sorted(res.get("exchanges") or [], key=lambda x: -float(x.get("score") or 0))
    return ex

# ---------------- cutting ----------------
def bounds(segs, i):
    s = segs[i]; ws = s["words"]
    prev_end = segs[i - 1]["words"][-1]["e"] if i > 0 else 0
    next_start = segs[i + 1]["words"][0]["s"] if i + 1 < len(segs) else ws[-1]["e"] + 1
    a = max(ws[0]["s"] - 0.18, (prev_end + ws[0]["s"]) / 2)
    b = min(ws[-1]["e"] + 0.30, (ws[-1]["e"] + next_start) / 2)
    return round(a, 3), round(b, 3)

def line_ok(seg):
    t = seg["t"]
    if seg["conf"] < 0.55 or len(t.split()) < 3: return False
    if not re.search(r"[.!?…\"']\s*$", t): return False           # must end like a full sentence
    if re.search(r"[♪♫]", t): return False
    d = seg["e"] - seg["s"]; return 1.2 <= d <= 13

def loud_enough(path, ai, a, b):
    out = subprocess.run(["ffmpeg", "-v", "info", "-ss", str(a), "-t", str(b - a), "-i", path, "-map", f"0:a:{ai}",
                          "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True).stderr
    m = re.search(r"mean_volume:\s*(-?[\d.]+)", out)
    return bool(m) and float(m.group(1)) > -38

def cut(path, ai, a, b, out):
    sh(["ffmpeg", "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", path, "-t", f"{b - a:.3f}", "-map", "0:v:0", "-map", f"0:a:{ai}",
        "-vf", "scale=-2:1080:flags=lanczos,fps=30,format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-af", "afade=t=in:d=0.04,areverse,afade=t=in:d=0.06,areverse",
        "-movflags", "+faststart", out])

def concat(parts, out):
    lst = out + ".txt"; open(lst, "w").write("".join(f"file '{p}'\n" for p in parts))
    sh(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", out])

def lkey(t): return hashlib.sha1(norm(t).encode()).hexdigest()[:12]

# ---------------- main ----------------
def main():
    state = jload(STATE, {})
    state.setdefault("done", {}); state.setdefault("fail", {}); state.setdefault("line_bank", [])
    t, ep, k = pick_title(state)
    if not t: log("E:notitles"); return 0
    slug = re.sub(r"[^a-z0-9]+", "", t["title"].lower())[:24] + (f"s{int(t.get('season') or 1)}e{int(ep):02d}" if ep is not None else "")
    def fail(code):
        state["fail"][k] = state["fail"].get(k, 0) + 1; log(code); json.dump(state, open(STATE, "w"), indent=1); return 1
    path = asyncio.run(fetch_file(t, ep, state))
    json.dump(state, open(STATE, "w"), indent=1)
    if not path: return fail("E:nomedia")
    info = probe(path); dur = float(info["format"].get("duration") or 0)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), {})
    if (v.get("height") or 0) < 1000 and (v.get("width") or 0) < 1800: return fail("E:lowres")
    order, auds = english_track(info)
    ai = next((i for i in (order or []) if is_english(path, i, dur)), None)
    if ai is None: return fail("E:noenglish")
    log(f"A:{ai}/{len(auds)}")
    wav = os.path.join(WORK, "full.wav"); extract_wav(path, ai, wav)
    segs = transcribe(wav); log(f"T:{len(segs)}")
    if len(segs) < 30: return fail("E:fewlines")
    bank = set(state["line_bank"])
    exs = pick_exchanges(t["title"], segs, bank)
    os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
    made, used_ids = [], set()
    for x in exs:
        if len(made) >= MAX_EXCHANGES: break
        ids = [int(i) for i in (x.get("ids") or []) if str(i).lstrip("-").isdigit() and 0 <= int(i) < len(segs)]
        if not (1 <= len(ids) <= 3) or used_ids & set(ids): continue
        if any(not line_ok(segs[i]) or lkey(segs[i]["t"]) in bank for i in ids): log("L:rej"); continue
        bs = [bounds(segs, i) for i in ids]
        total = sum(b - a for a, b in bs)
        if not (5 <= total <= 30) or any(not loud_enough(path, ai, a, b) for a, b in bs): log("L:rej"); continue
        n = len(made) + 1; parts = []
        try:
            for j, (a, b) in enumerate(bs):
                p = os.path.join(WORK, "out", f"{slug}-x{n}-p{j}.mp4"); cut(path, ai, a, b, p); parts.append(p)
            final = os.path.join(WORK, "out", f"tg-{slug}-x{n}.mp4"); concat(parts, final)
        except Exception as e:
            note(cut_err=str(e)[:200]); log("C:x"); continue
        for p in parts: os.remove(p)
        used_ids |= set(ids); bank |= {lkey(segs[i]["t"]) for i in ids}
        made.append({"file": os.path.basename(final), "title": t["title"], "type": t.get("type"), "season": t.get("season"),
                     "episode": ep, "hook": (x.get("hook") or "")[:60], "score": x.get("score"),
                     "lines": [{"t": segs[i]["t"], "start": a, "end": b} for i, (a, b) in zip(ids, bs)],
                     "seconds": round(total, 2), "audio_track": ai, "status": "ready", "made": time.strftime("%Y-%m-%dT%H:%M:%S")})
    log(f"X:{len(made)}")
    if not made: return fail("E:noexchange")
    man = os.path.join(WORK, "out", f"tg-{slug}.json"); json.dump(made, open(man, "w"), indent=1)
    state["done"][k] = {"made": len(made), "at": time.strftime("%Y-%m-%d")}
    state["line_bank"] = sorted(bank)[-5000:]
    json.dump(state, open(STATE, "w"), indent=1)
    return 0

if __name__ == "__main__":
    try: rc = main()
    except Exception as e:
        note(error=f"{type(e).__name__}: {str(e)[:300]}"); log("E:crash"); rc = 1
    from tg_common import NOTES
    json.dump(NOTES, open(os.path.join(WORK, "notes.json"), "w"), indent=1, default=str)
    sys.exit(rc)
