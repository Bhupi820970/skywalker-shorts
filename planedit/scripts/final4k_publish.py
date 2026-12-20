"""Auto-post finished edits from the private Final 4K Telegram channel to YouTube Shorts (BiBi Dec 20).

publish.yml runs this. One video per run, oldest unposted first, only edits uploaded after POST_SINCE (older demo
edits are never posted). Every posted / failed Telegram message id is remembered in data/posted_final4k.enc
(encrypted) so a video is never posted twice. Upload goes through the existing SKY_YT_* YouTube API secrets.
Public repo: logs are coded only (no titles, channel names or ids)."""
import asyncio, os, re, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))

STATE = "data/posted_final4k.enc"
POST_SINCE = "2026-12-20T15:45:00+00:00"   # edits uploaded before the caption / logo / light fixes are demos: never posted
MIN_GAP_MIN = 140                          # >= 2h20m guard for 7 peak-time slots/day (3h apart, absorbs cron jitter)
MAX_FAILS = 3
DEFAULT_TITLE = "This scene hits different"
BASE_TAGS = ["Shorts", "movieedit", "edit"]


def log(c): print(c, flush=True)


# ---------------- pure logic (unit-tested) ----------------
_RAND_TAG = re.compile(r"^#[0-9a-f]{8}$")


def meta_from_caption(caption):
    """Telegram caption (title / description / #tags / credits paragraphs) -> {title, description, tags}."""
    txt = str(caption or "").strip()
    tags, paras = [], []
    for para in re.split(r"\n\s*\n", txt):
        p = para.strip()
        if not p:
            continue
        words = p.split()
        if words and all(w.startswith("#") for w in words):
            tags += [w for w in words if not _RAND_TAG.match(w)]
            continue
        paras.append(p)
    title = re.sub(r"\s+", " ", paras[0]).strip() if paras else ""
    title = title.replace("<", "").replace(">", "")
    if not title or _RAND_TAG.match(title):
        title = DEFAULT_TITLE
    if "#shorts" not in title.lower() and len(title) + 8 <= 100:
        title += " #Shorts"
    title = title[:100].rstrip()
    seen, clean = set(), []
    for t in tags + ["#" + x for x in BASE_TAGS]:
        k = t.lstrip("#").lower()
        if k and k not in seen and re.fullmatch(r"[A-Za-z0-9_]+", t.lstrip("#")):
            seen.add(k); clean.append(t.lstrip("#"))
    body = "\n\n".join(paras[1:]) if len(paras) > 1 else ""
    desc = (body + "\n\n" if body else "") + " ".join("#" + t for t in clean)
    return {"title": title, "description": desc.strip(), "tags": clean[:15]}


def is_video(msg):
    """True for an mp4 / video message."""
    if getattr(msg, "video", None):
        return True
    doc = getattr(msg, "document", None)
    return bool(doc and str(getattr(doc, "mime_type", "") or "").startswith("video/"))


def _utc(d):
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def pick_next(msgs, state, since):
    """Oldest video message after 'since' that was never posted and has not failed MAX_FAILS times, or None."""
    done = state.get("posted") or {}
    fails = state.get("failed") or {}
    for m in sorted(msgs, key=lambda m: m.id):
        if not is_video(m):
            continue
        if _utc(m.date) < since or str(m.id) in done or int((fails.get(str(m.id)) or {}).get("n", 0)) >= MAX_FAILS:
            continue
        return m
    return None


def gap_ok(state, now, min_gap_min=MIN_GAP_MIN):
    last = state.get("last_post_at")
    if not last:
        return True
    return now - datetime.fromisoformat(last) >= timedelta(minutes=min_gap_min)


def mark_posted(state, msg_id, video_id, now):
    state.setdefault("posted", {})[str(msg_id)] = {"yt": video_id, "at": now.isoformat()}
    (state.get("failed") or {}).pop(str(msg_id), None)
    state["last_post_at"] = now.isoformat()
    return state


def mark_failed(state, msg_id, err, now):
    f = state.setdefault("failed", {}).setdefault(str(msg_id), {"n": 0})
    f["n"] = int(f.get("n", 0)) + 1; f["err"] = str(err)[:120]; f["at"] = now.isoformat()
    return state


# ---------------- Telegram + YouTube ----------------
async def run():
    from common import load_enc, save_enc, tg_client, channels
    dry = os.environ.get("DRY_RUN") == "1"
    now = datetime.now(timezone.utc)
    since = datetime.fromisoformat(os.environ.get("POST_SINCE") or POST_SINCE)
    state = load_enc(STATE, {})
    if not gap_ok(state, now) and os.environ.get("FORCE_NOW") != "1" and not dry:
        log("P:gap"); return 0
    tmp = None
    c = await tg_client()
    try:
        ch = (await channels(c, ("Final_4K_Outputs",)))["Final_4K_Outputs"]
        msgs = []
        async for m in c.iter_messages(ch, limit=300):
            if _utc(m.date) < since:
                break                      # newest first: everything after this is older
            msgs.append(m)
        m = pick_next(msgs, state, since)
        if m is None:
            log("P:none"); return 0
        meta = meta_from_caption(m.message or "")
        log(f"P:pick:{len(msgs)}")
        if dry:
            log("P:dry"); return 0
        tmp = os.path.join(tempfile.mkdtemp(), "v.mp4")
        await c.download_media(m, file=tmp)
    finally:
        await c.disconnect()
    try:
        repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        sys.path.insert(0, os.path.join(repo, "scripts")); sys.path.insert(0, repo)
        import yt_upload as YT
        tok = YT.access_token()
        video = YT.resumable_upload(tok, tmp, YT.video_body(meta, None))
        save_enc(STATE, mark_posted(state, m.id, video.get("id"), now)); log("P:ok")
        return 0
    except Exception as e:
        quota = type(e).__name__ == "QuotaError"
        if not quota:
            save_enc(STATE, mark_failed(state, m.id, type(e).__name__, now))
        log(f"P:err:{type(e).__name__}")
        return 0 if quota else 1
    finally:
        try: os.remove(tmp)
        except Exception: pass


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
