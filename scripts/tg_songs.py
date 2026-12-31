"""Songs live in Telegram (BiBi Dec 15): "<PREFIX> Songs" forum group, one topic per genre, plus shared "Common Songs".
  add:  python tg_songs.py add <dir>      posts every <Genre>__<Title>.mp3 into its genre topic (skips ones already there);
                                          COMMON=1 also posts into Common Songs
  pick: python tg_songs.py pick <out.mp3> [genre] [title words]
        exact title match first, else a random song of that genre from this repo's group, then Common Songs.
        Exit 2 when nothing found (caller then uses the local music/ folder). Coded logs only."""
import asyncio, glob, os, random, re, sys
from telethon import TelegramClient, functions
from telethon.sessions import StringSession
P = os.environ.get("PREFIX", "")

def norm(t): return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()

async def group(c, name):
    for d in await c.get_dialogs():
        if d.is_channel and d.name == name: return d.entity
    return None

async def topics(c, g):
    r = await c(functions.messages.GetForumTopicsRequest(peer=g, offset_date=None, offset_id=0, offset_topic=0, limit=100))
    return {t.title.lower(): t.id for t in r.topics if getattr(t, "title", None)}

async def songs_in(c, g, tid):
    out = []
    async for m in c.iter_messages(g, reply_to=tid, limit=500):
        if m.audio or (m.document and (m.file.mime_type or "").startswith("audio")): out.append(m)
    return allowed(out)                                     # banned songs never enter any pool

async def add(c, d):
    targets = [f"{P} Songs"] + (["Common Songs"] if os.environ.get("COMMON") == "1" else [])
    for name in targets:
        g = await group(c, name)
        if not g: print("SG:nogroup"); continue
        tp = await topics(c, g)
        for f in sorted(glob.glob(os.path.join(d, "*__*.mp3"))):
            genre, title = os.path.basename(f)[:-4].split("__", 1); title = title.replace("_", " ")
            if is_banned(title) or is_banned(os.path.basename(f)): print("SG:banned"); continue
            tid = tp.get(genre.lower())
            if not tid: print("SG:notopic"); continue
            have = {norm(m.message) for m in await songs_in(c, g, tid)}
            if norm(title) in have: print("SG:have"); continue
            await c.send_file(g, f, reply_to=tid, caption=title, attributes=None); print("SG:add")
            await asyncio.sleep(2)

# BiBi Dec 21: a missing song never fails the render -> next best mood-matched HARD-BEAT song (never soft/ambient).
HARD = ("montagem", "funk", "phonk", "slowed", "passo", "sem demora", "mandala", "royal", "struct", "matadora", "dune",
        "pyre", "luz roja", "velas", "metamorphosis", "murder", "zora", "power", "elder", "nada", "guerreiro", "criminal",
        "interworld", "kordhell", "drift", "trap", "bass")
SOFT = ("snowfall", "time", "idea", "solitude", "dark beach", "after dark", "piano", "ambient", "lofi", "lo fi", "acoustic",
        "moon river", "unchained", "wonderful world", "summer place", "falling in love", "night we met", "sweater weather",
        "another love", "summertime sadness", "creep", "perfect girl", "taking flight", "veridis", "duvet", "let it happen",
        "moth to a flame", "les", "kiss", "romantic", "sad", "love", "lullaby", "calm", "relax", "sleep", "rain")
MOOD_PREF = (
    (("dark", "villain", "gangster", "smooth", "evil", "crime", "menace"), ("criminal", "mandala", "royal", "luz roja", "velas", "elder")),
    (("hype", "swagger", "flex", "money", "boss", "party"), ("passo", "sem demora", "zora", "power", "matadora", "funk")),
    (("intense", "aggressive", "war", "action", "fight", "rebel", "epic", "rage"), ("struct", "metamorphosis", "murder", "dune", "pyre", "guerreiro", "royal")),
)

def _has(text, word):
    return re.search(r"(^| )" + re.escape(word) + r"( |$)", text) is not None

def song_score(caption, mood):
    """-> score or None (soft / not hard-beat). Pure, unit-tested."""
    t = norm(caption); m = norm(mood)
    if not t or any(_has(t, w) for w in SOFT): return None
    hard = sum(1 for w in HARD if _has(t, w))
    if not hard: return None
    pref = 0
    for moods, words in MOOD_PREF:
        if any(_has(m, x) for x in moods):
            pref += sum(2 for w in words if _has(t, w))
    return hard + pref

# Dec 31 review: prefer stronger-performing songs among mood fallbacks.
# Exact songs requested by a plan are picked before this fallback.
PROVEN_FALLBACK = ("heavenly jumpstyle", "montagem mizuki", "funk power", "pyre", "montagem guerreiro")
WEAK_FALLBACK = ("montagem dune", "montagem santa fe 2")


def fallback_index(captions, mood, avoid=""):
    """index of the best hard-beat, mood-matched caption (ties: first), or None."""
    best = None; av = norm(avoid)
    for i, cap in enumerate(captions):
        sc = song_score(cap, mood)
        if sc is None or (av and norm(cap) == av): continue
        t = norm(cap)
        if any(_has(t, w) for w in PROVEN_FALLBACK): sc += 1.5
        if any(_has(t, w) for w in WEAK_FALLBACK): sc -= 1.5
        if best is None or sc > best[0]: best = (sc, i)
    return None if best is None else best[1]

# Permanently banned songs (config/music_denylist.json) are never picked: not as the exact song a plan names,
# not as the mood fallback, not as a random pick. A plan that names a banned song still gets an edit, with the
# best allowed hard-beat song for its mood instead.
_CFG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config")
_DENY_PATH = os.path.join(_CFG_DIR, "music_denylist.json")
_SONG_DENY_PATH = os.path.join(_CFG_DIR, "song_denylist.json")

def deny_entries(path=None):
    import json
    paths = [path] if path else [_DENY_PATH, _SONG_DENY_PATH]
    out = []
    for p in paths:
        try:
            out.extend(e for e in (json.load(open(p)).get("entries") or []) if isinstance(e, dict))
        except Exception:
            pass
    return out

def _flat(t): return re.sub(r"[^a-z0-9]+", "", (t or "").lower())

def msg_text(m):
    """caption plus the audio file name / performer / title tags, so a renamed caption cannot hide a song."""
    parts = [getattr(m, "message", "") or ""]
    try: parts.append(getattr(getattr(m, "file", None), "name", "") or "")
    except Exception: pass
    try:
        for a in (getattr(getattr(m, "document", None), "attributes", None) or []):
            for k in ("file_name", "performer", "title"):
                v = getattr(a, k, None)
                if v: parts.append(str(v))
    except Exception:
        pass
    return " ".join(parts)

def is_banned(text, entries=None):
    """True if this song text (caption / file name / requested song name) is on the permanent denylist."""
    blob = _flat(text)
    if not blob: return False
    for e in (deny_entries() if entries is None else entries):
        ef = (e.get("file") or "").lower()
        if ef and ef in (text or "").lower(): return True
        es = _flat(e.get("source_id") or "")
        if es and len(es) >= 8 and es in blob: return True
        need = [_flat(x) for x in (e.get("all_of") or []) if _flat(x)]
        if need:
            if all(x in blob for x in need): return True
            continue
        for key in ("artist", "title", "file", "source_id"):
            val = _flat(e.get(key) or "")
            if len(val) >= 8 and val in blob: return True
    return False

def allowed(msgs, entries=None):
    ents = deny_entries() if entries is None else entries
    return [m for m in msgs if not is_banned(msg_text(m), ents)]

MIN_FULL_SEC = 70.0   # a song shorter than this cannot cover a full edit (<= 60 s) -> treated as a short clip

def song_dur(m):
    """duration in seconds from the Telegram audio attributes, 0 when unknown."""
    try:
        d = getattr(getattr(m, "file", None), "duration", None)
        if d: return float(d)
    except Exception:
        pass
    try:
        for a in (getattr(getattr(m, "document", None), "attributes", None) or []):
            d = getattr(a, "duration", None)
            if d: return float(d)
    except Exception:
        pass
    return 0.0

def is_short(m, min_sec=MIN_FULL_SEC):
    d = song_dur(m)
    return 0 < d < min_sec          # unknown duration is not treated as short

def full_only(msgs):
    """drop short clips; if every candidate is short keep the longest ones (never fail the render)."""
    full = [m for m in msgs if not is_short(m)]
    if full or not msgs: return full
    best = max(song_dur(m) for m in msgs)
    return [m for m in msgs if song_dur(m) >= best]

async def pick(c, out, genre="", words=""):
    pools = []
    for name in (f"{P} Songs", "Common Songs"):
        g = await group(c, name)
        if not g: continue
        tp = await topics(c, g); allm, gm = [], []
        for t, tid in tp.items():
            ms = await songs_in(c, g, tid); allm += ms
            if t == genre.lower(): gm += ms
        pools.append((allm, gm))
    w = norm(words)
    if w and is_banned(words):                               # plan names a banned song -> mood fallback instead
        print("SG:banned"); w = ""
    short_exact = []
    if w:                                                   # the exact song the plan asked for, anywhere
        for allm, _ in pools:
            hit = [m for m in allm if w in norm(m.message)]
            full = [m for m in hit if not is_short(m)]
            if full: await c.download_media(full[0], out); print("SG:pickx"); return 0
            short_exact += hit
        if short_exact: print("SG:short")                    # only a short clip of the asked song -> try SONG_BOT or full-length fallback
        # Fallback: fetch the missing named song via Telegram SONG_BOT and save it into "<PREFIX> Songs" library
        if (os.environ.get("SONG_BOT") or "").strip():
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import tg_song_bot
                sb_info = await tg_song_bot.fetch_song_from_bot(c, words, out, denylist_fn=is_banned)
                if sb_info and os.path.exists(out):
                    g = await group(c, f"{P} Songs")
                    if g:
                        tp = await topics(c, g)
                        tid = tp.get((genre or "").lower()) or tp.get("hype") or (next(iter(tp.values())) if tp else None)
                        if tid:
                            cap = str(words).strip()[:120]
                            await c.send_file(g, out, reply_to=tid, caption=cap, attributes=None)
                            print("SG:botadd")
                    print("SG:pickx"); return 0
            except Exception:
                print("SG:boterr")
    for allm, _ in pools:                                   # asked song missing -> best hard-beat song for the mood
        cand = full_only(allm)
        i = fallback_index([m.message or "" for m in cand], genre)
        if i is not None:
            await c.download_media(cand[i], out); print("SG:fallback"); return 0
    for allm, gm in pools:                                  # else a song of that mood
        pool = gm or ([] if genre else allm)
        pool = full_only(pool)
        if pool: await c.download_media(random.choice(pool), out); print("SG:pickr"); return 0
    if short_exact:                                         # nothing full-length anywhere -> the short clip as last resort
        await c.download_media(short_exact[0], out); print("SG:pickx"); return 0
    print("SG:none"); return 2

async def main():
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    try:
        if sys.argv[1] == "add": await add(c, sys.argv[2]); return 0
        return await pick(c, sys.argv[2], *(sys.argv[3:5]))
    finally: await c.disconnect()

if __name__ == "__main__": sys.exit(asyncio.run(main()))
