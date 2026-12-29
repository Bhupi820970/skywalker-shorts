"""Edit_Data_Vault cache (data only): tiny JSON per title/source with subtitles + scene index (matched dialogue
blocks, montage shots). Read before a render so repeat edits skip re-scanning; written after a render.
Fail-safe: every error -> short coded warning (no titles/ids), never fails the edit."""
import io, json, os, re, random, hashlib
from common import log, norm

VAULT = os.environ.get("SKY_EDIT_DATA_VAULT", "").strip() or "Skywalker_Edit_Data"   # Skywalker-only (missing -> cache skipped)
# The cache forum that really exists is named differently from the old default: accept it as a fallback (by name only).
VAULT_FALLBACKS = ("Edit_Data_Vault",)
VER = 1

def src_key(plan, k):
    base = norm(plan.get("title") or "") + "|" + str(plan.get("year") or "") + "|" + str(plan.get("season") or "") + "|" + str(k)
    return hashlib.sha1(base.encode()).hexdigest()[:16]

def _base(plan):
    t = re.sub(r"\s+", " ", str(plan.get("title") or "untitled")).strip()[:90]
    return t + (f" ({plan['year']})" if plan.get("year") else "")

def _int(x):
    try: return int(x)
    except Exception: return None

def topic_title(plan):
    """clean searchable topic: 'Title (Year)' for movies; 'Title (Year) S01E01' (single episode) or
    'Title (Year) S01' (multi-episode plan) for series/anime/cartoons; no '(Year)' when year is unknown."""
    base = _base(plan)
    ct = str(plan.get("content_type") or "").lower(); kind = str(plan.get("kind") or "").lower()
    eps = [_int(e) for e in (plan.get("episodes") or []) if _int(e) is not None]
    sea = _int(plan.get("season"))
    if ct == "movie" and not eps: return base
    if not (eps or sea is not None or ct in ("series", "anime", "cartoon") or kind in ("series", "anime", "cartoon")):
        return base
    if sea is None and not eps: return base
    sea = 1 if sea is None else sea
    if len(eps) == 1: return f"{base} S{sea:02d}E{eps[0]:02d}"
    return f"{base} S{sea:02d}"

def topic_names(plan):
    """preferred name first, then legacy names ('Title (Year)', bare 'Title') so older caches are never orphaned."""
    out = []
    for n in (topic_title(plan), _base(plan), re.sub(r"\s+", " ", str(plan.get("title") or "untitled")).strip()[:90]):
        if n and n not in out: out.append(n)
    return out

def block_key(start_txt, end_txt):
    return norm(start_txt or "")[:80] + "|" + norm(end_txt or "")[:80]

def _vnorm(t):
    return re.sub(r"\s+", " ", str(t or "")).strip().lower()

async def _vault(c):
    """Existing cache forum/channel by name, case-insensitive: configured name first, then the known real name.
    Never creates a channel. -> entity or None."""
    want = []
    for n in (VAULT,) + tuple(VAULT_FALLBACKS):
        n = _vnorm(n)
        if n and n not in want: want.append(n)
    found = {}
    async for d in c.iter_dialogs():
        nm = _vnorm(getattr(d, "name", ""))
        if nm in want and (getattr(d, "is_channel", False) or getattr(d, "is_group", False)):
            ent = d.entity
            # prefer the topics (forum) version when two dialogs share the name
            if nm not in found or (getattr(ent, "forum", False) and not getattr(found[nm], "forum", False)):
                found[nm] = ent
    for n in want:
        if n in found:
            return found[n]
    return None

async def _topics(c, ch):
    from telethon import functions
    try:
        res = await c(functions.messages.GetForumTopicsRequest(peer=ch, offset_date=0, offset_id=0, offset_topic=0, limit=100))
    except Exception:
        res = await c(functions.channels.GetForumTopicsRequest(channel=ch, offset_date=0, offset_id=0, offset_topic=0, limit=100))
    return {getattr(t, "title", None): getattr(t, "id", None) for t in getattr(res, "topics", []) if getattr(t, "id", None)}

async def load(c, plan, keys):
    """-> {src_key_name: cache dict}; {} on any problem"""
    out = {}
    try:
        ch = await _vault(c)
        if ch is None: log("VC:w:novault"); return {}
        tops = await _topics(c, ch)
        tids = [tops[n] for n in topic_names(plan) if tops.get(n)]
        if not tids: log("VC:miss"); return {}
        want = {f"tgef_cache_{src_key(plan, k)}.json": k for k in keys}
        for tid in tids:    # preferred topic first; legacy topics fill anything still missing (newest file wins)
            if len(out) == len(want): break
            async for m in c.iter_messages(ch, reply_to=tid, limit=200):
                fn = getattr(getattr(m, "file", None), "name", None)
                if fn in want and want[fn] not in out and (m.file.size or 0) < 32 * 2**20:
                    b = io.BytesIO(); await c.download_media(m, file=b)
                    d = json.loads(b.getvalue().decode())
                    if isinstance(d, dict) and d.get("v") == VER: out[want[fn]] = d
        log(f"VC:hit:{len(out)}")
    except Exception as e:
        log(f"VC:w:load:{type(e).__name__}"); return {}
    return out

async def save(c, plan, caches):
    """caches: {k: dict}; one small JSON file per source into the title topic (created when missing)"""
    try:
        if not caches: return
        ch = await _vault(c)
        if ch is None: log("VC:w:novault"); return
        from telethon import functions
        tt = topic_title(plan); tops = await _topics(c, ch); tid = tops.get(tt)
        if not tid:   # keep writing into an existing legacy topic of this title (nothing gets split or orphaned)
            tt = next((n for n in topic_names(plan) if tops.get(n)), tt); tid = tops.get(tt)
        if not tid:
            upd = await c(functions.messages.CreateForumTopicRequest(peer=ch, title=tt, random_id=random.getrandbits(63)))
            for u in getattr(upd, "updates", []):
                msg = getattr(u, "message", None)
                if msg and getattr(msg, "id", None): tid = msg.id; break
            if not tid: tid = (await _topics(c, ch)).get(tt)
        if not tid: log("VC:w:notopic"); return
        for k, d in caches.items():
            d = {**d, "v": VER}
            b = io.BytesIO(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode()); b.name = f"tgef_cache_{src_key(plan, k)}.json"
            await c.send_file(ch, b, reply_to=tid, force_document=True, caption="edit cache v1")
        log(f"VC:saved:{len(caches)}")
    except Exception as e:
        log(f"VC:w:save:{type(e).__name__}")

def merge(old, new):
    """keep old knowledge, newest wins per block; subs kept when the new run had none (streaming)"""
    o = dict(old or {}); n = dict(new or {})
    out = {"v": VER, "subs": n.get("subs") or o.get("subs") or [],
           "blocks": {**(o.get("blocks") or {}), **(n.get("blocks") or {})},
           "shots": sorted(set(round(float(x), 2) for x in (o.get("shots") or []) + (n.get("shots") or [])))[-400:],
           "duration": n.get("duration") or o.get("duration")}
    # BiBi Dec 18: keep saved speech-recognition results and clip ranges for this title.
    # Speech results belong to one exact source file; if the file changed, only the new file's results are kept.
    fp_o, fp_n = o.get("src_fp"), n.get("src_fp")
    if fp_n and fp_o and fp_n != fp_o:
        voice = dict(n.get("voice") or {})
        fp = fp_n
    else:
        voice = {**(o.get("voice") or {}), **(n.get("voice") or {})}
        fp = fp_n or fp_o
    if fp: out["src_fp"] = fp
    so_ = n.get("subs_origin") if n.get("subs") else o.get("subs_origin")
    if so_: out["subs_origin"] = so_
    if voice:
        keys = list(voice)[-1500:]
        out["voice"] = {kk: voice[kk] for kk in keys}
    clips = {**(o.get("clips") or {}), **(n.get("clips") or {})}
    if clips: out["clips"] = clips
    return out
