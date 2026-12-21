"""Auto-post finished edits from the private Final 4K Telegram channel to YouTube Shorts (BiBi Dec 20).

publish.yml runs this. One video per run, oldest unposted first, only edits uploaded after POST_SINCE (older demo
edits are never posted). Every posted / failed Telegram message id is remembered in data/posted_final4k.enc
(encrypted) so a video is never posted twice. Upload goes through the existing SKY_YT_* YouTube API secrets.
Public repo: logs are coded only (no titles, channel names or ids)."""
import asyncio, os, re, sys, tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))

STATE = "data/posted_final4k.enc"
POST_SINCE = "2026-12-21T11:02:02+00:00"   # only edits uploaded from the chosen start edit onward are posted; earlier ones are skipped
MIN_GAP_MIN = 140                          # >= 2h20m guard for 7 peak-time slots/day (3h apart, absorbs cron jitter)
MAX_FAILS = 3
MIN_POST_SEC = 25.0                        # BiBi Dec 20: never post an edit shorter than 25 s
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


def video_duration(msg):
    """seconds from the Telegram video attributes, or None when Telegram does not say."""
    f = getattr(msg, "file", None)
    d = getattr(f, "duration", None) if f is not None else None
    if d:
        return float(d)
    for holder in (getattr(msg, "video", None), getattr(msg, "document", None)):
        for a in (getattr(holder, "attributes", None) or []):
            if getattr(a, "duration", None):
                return float(a.duration)
    return None


def mark_skipped(state, msg_id, dur, now):
    state.setdefault("skipped", {})[str(msg_id)] = {"why": "short", "dur": round(float(dur), 1), "at": now.isoformat()}
    return state


def _utc(d):
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def pick_next(msgs, state, since, now=None):
    """Oldest video message after 'since' that was never posted, never skipped and has not failed MAX_FAILS times,
    or None. Videos shorter than MIN_POST_SEC are marked skipped in the ledger and never posted."""
    done = state.get("posted") or {}
    fails = state.get("failed") or {}
    for m in sorted(msgs, key=lambda m: m.id):
        if not is_video(m):
            continue
        if _utc(m.date) < since or str(m.id) in done or str(m.id) in (state.get("skipped") or {}) \
                or int((fails.get(str(m.id)) or {}).get("n", 0)) >= MAX_FAILS:
            continue
        d = video_duration(m)
        if d is not None and d < MIN_POST_SEC:
            mark_skipped(state, m.id, d, now or datetime.now(timezone.utc)); log("P:skip:short")
            continue
        return m
    return None


def probe_duration(path):
    import subprocess
    try:
        return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                              "-of", "default=nk=1:nw=1", path], text=True, timeout=60).strip())
    except Exception:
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
def use_publish_session():
    """BiBi Dec 21: publishing has its OWN Telegram login (TG_PUBLISH_SESSION) so it can read the finished-edits
    channel while a render uses TG_SESSION. Falls back to TG_SESSION only when the dedicated login is not set."""
    own = (os.environ.get("TG_PUBLISH_SESSION") or "").strip()
    if own:
        os.environ["TG_SESSION"] = own
        log("P:session:own")
    else:
        log("P:session:shared")
    return bool(own)


async def run():
    from common import load_enc, save_enc, tg_client, channels
    dry = os.environ.get("DRY_RUN") == "1"
    now = datetime.now(timezone.utc)
    since = datetime.fromisoformat(os.environ.get("POST_SINCE") or POST_SINCE)
    state = load_enc(STATE, {})
    if not gap_ok(state, now) and os.environ.get("FORCE_NOW") != "1" and not dry:
        log("P:gap"); return 0
    tmp = None
    use_publish_session()
    c = await tg_client()
    try:
        ch = (await channels(c, ("Final_4K_Outputs",)))["Final_4K_Outputs"]
        msgs = []
        async for m in c.iter_messages(ch, limit=300):
            if _utc(m.date) < since:
                break                      # newest first: everything after this is older
            msgs.append(m)
        n_skip = len(state.get("skipped") or {})
        m = pick_next(msgs, state, since, now)
        if len(state.get("skipped") or {}) != n_skip and not dry:
            save_enc(STATE, state)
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
    d = probe_duration(tmp)
    if d is not None and d < MIN_POST_SEC:     # Telegram said nothing / wrong: the file itself decides
        save_enc(STATE, mark_skipped(state, m.id, d, now)); log("P:skip:short")
        try: os.remove(tmp)
        except Exception: pass
        return 0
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
