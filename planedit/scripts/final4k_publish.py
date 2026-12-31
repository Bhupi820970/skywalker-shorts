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
MIN_GAP_MIN = 480                          # >= 8h guard for 2 peak-time slots/day (9h apart, absorbs cron jitter)
MAX_FAILS = 3
MIN_POST_SEC = 25.0                        # BiBi Dec 20: never post an edit shorter than 25 s
DEFAULT_TITLE = "This scene hits different"
BASE_TAGS = ["Shorts", "movieedit", "edit"]


def log(c): print(c, flush=True)


# ---------------- pure logic (unit-tested) ----------------
_RAND_TAG = re.compile(r"^#[0-9a-f]{8}$")



_GENERIC_TAGS = {
    "shorts", "short", "edit", "edits", "movieedit", "movieedits", "animeedit", "animeedits",
    "amv", "sigma", "legend", "viral", "trending", "fyp", "comedy", "action", "romance",
    "drama", "movie", "anime", "series", "film",
    "youtubeshorts", "ytshorts", "movieclips", "moviescenes", "animescenes", "animeclips",
    "cinema", "filmedit", "fanedit", "cinematic", "cinematicedit", "videoedit", "montage",
    "hollywood", "animation", "cartoon", "horror", "fight", "phonk", "aura", "skywalker",
    "iconicscenes", "storytelling", "entertainment", "seriesedit", "4k",
}


def _series_from_tags(tags):
    """First caption hashtag that names a movie, series, or character."""
    for t in tags:
        raw = t.lstrip("#")
        if not raw or raw.lower() in _GENERIC_TAGS or _RAND_TAG.match("#" + raw):
            continue
        if not re.fullmatch(r"[A-Za-z0-9_]+", raw):
            continue
        name = raw.replace("_", " ")
        name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
        name = re.sub(r"(?<=[A-Za-z])(?=[0-9])", " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        if len(name) >= 3:
            return name
    return ""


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
    # Dec 28 review: recent Shorts whose YouTube title was only a vague hook
    # (no character or series name) stayed at 1-8 views. Older winners named
    # the character and the movie/series. Put the first specific hashtag back
    # into the title when the hook itself does not already name it.
    series = _series_from_tags(tags)
    # Dec 31 review: named characters and series outperformed generic titles.
    # Replace only the existing generic fallback title.
    if series and re.sub(r"\s+#shorts\b", "", title, flags=re.I).strip().casefold() == DEFAULT_TITLE.casefold():
        second = _series_from_tags([t for t in tags if t.lstrip("#").replace("_", " ").lower() not in
                                    {series.lower(), series.replace(" ", "").lower()}])
        title = f"{second} | {series}" if second and len(second) + len(series) < 85 else series
    suffix = ""
    if series and series.lower() not in title.lower():
        suffix = " | " + series
    has_shorts = "#shorts" in title.lower()
    tail = suffix + ("" if has_shorts else " #Shorts")
    if len(title) + len(tail) <= 100:
        title += tail
    elif len(title) + len(suffix) <= 100:
        title += suffix
    elif len(tail) < 60:
        # Keep the identifying movie/series name when a long hook is shortened.
        room = 100 - len(tail)
        cut = title[:room + 1]
        title = (cut.rsplit(" ", 1)[0] if " " in cut else title[:room]).rstrip(" |-,:;")
        while " " in title and title.rsplit(" ", 1)[-1].lower() in {
                "a", "an", "the", "and", "or", "to", "for", "of", "in", "on", "who", "finally"}:
            title = title.rsplit(" ", 1)[0].rstrip(" |-,:;")
        if not title:
            title = cut[:room].rstrip()
        title += tail
    else:
        title = title[:100].rstrip()
    seen, clean = set(), []
    for t in tags + ["#" + x for x in BASE_TAGS]:
        k = t.lstrip("#").lower()
        if k and k not in seen and re.fullmatch(r"[A-Za-z0-9_]+", t.lstrip("#")):
            seen.add(k); clean.append(t.lstrip("#"))
    body = "\n\n".join(paras[1:]) if len(paras) > 1 else ""
    desc = (body + "\n\n" if body else "") + " ".join("#" + t for t in clean)
    return {"title": title, "description": desc.strip(), "tags": clean[:15]}


def enriched_meta(caption, kind=None):
    """Fuller upload text for both new and already queued videos; keeps the existing title."""
    meta = meta_from_caption(caption)
    try:
        from publish_text import enrich
        paras = []
        for para in re.split(r"\n\s*\n", str(caption or "").strip()):
            p = para.strip()
            if not p:
                continue
            words = p.split()
            if words and all(w.startswith("#") for w in words):
                continue
            paras.append(p)
        body = "\n\n".join(paras[1:]) if len(paras) > 1 else ""
        return enrich(meta, body=body, kind=kind)
    except Exception as e:
        log(f"P:meta:{type(e).__name__}")
        return meta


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


async def delete_watermarked(c, ch, m, state, now):
    """Block and permanently delete a finished edit that contains a foreign logo."""
    state.setdefault("skipped", {})[str(m.id)] = {"why": "logo", "at": now.isoformat()}
    from common import save_enc
    save_enc(STATE, state)
    try:
        await c.delete_messages(ch, [m.id], revoke=True)
        remaining = await c.get_messages(ch, ids=m.id)
        if remaining is not None and getattr(remaining, "media", None) is not None:
            raise RuntimeError("delete not confirmed")
    except Exception as e:
        log(f"P:logo:delete_failed:{type(e).__name__}")
        return False
    log("P:logo:deleted")
    return True


async def cleanup_watermarks(c, ch, msgs, state, since, now, dry=False):
    """Check queued edits without publishing anything."""
    import source_qc as SQ
    import tgstream
    checked = deleted = failed = 0
    target = os.environ.get("CLEANUP_TARGET_SIZE", "").strip()
    if target:
        if target.startswith("time:"):
            minute = target[5:]
            msgs = [m for m in msgs if is_video(m) and _utc(m.date).strftime("%Y-%m-%dT%H:%M") == minute]
        else:
            msgs = [m for m in msgs if is_video(m) and str(getattr(m.file, "size", "")) == target]
        log(f"P:cleanup:targets={len(msgs)}")
        if not msgs:
            previous = [v for v in (state.get("skipped") or {}).values()
                        if isinstance(v, dict) and v.get("why") == "logo"]
            log(f"P:cleanup:previous_logo_deletions={len(previous)}")
            return 1
    for m in sorted(msgs, key=lambda x: x.id, reverse=True):
        if not is_video(m) or _utc(m.date) < since:
            continue
        # Also remove recently posted copies that contain a foreign logo.
        recent = datetime(2026, 12, 26, tzinfo=timezone.utc)
        if str(m.id) in (state.get("posted") or {}) and _utc(m.date) < recent:
            continue
        sv = None
        try:
            sv, port = await tgstream._serve(c, m, m.file.size)
            url = f"http://127.0.0.1:{port}/final.mp4"
            ok, why = await asyncio.to_thread(SQ.check_watermarks, url, True)
        except Exception as e:
            ok, why = False, "unread"
            log(f"P:cleanup:err:{type(e).__name__}")
        finally:
            if sv is not None:
                try: sv.close()
                except Exception: pass
        checked += 1
        if not ok and why == "logo":
            if dry:
                log("P:cleanup:dry:logo")
            elif await delete_watermarked(c, ch, m, state, now):
                deleted += 1
            else:
                failed += 1
        elif not ok:
            failed += 1
            log("P:cleanup:unread")
        elif target:
            failed += 1
            log("P:cleanup:target_not_detected")
    log(f"P:cleanup:checked={checked}:deleted={deleted}:failed={failed}")
    return 1 if failed else 0


async def run():
    from common import load_enc, save_enc, tg_client, channels
    import source_qc as SQ
    dry = os.environ.get("DRY_RUN") == "1"
    cleanup = os.environ.get("CLEANUP_LOGOS") == "1"
    now = datetime.now(timezone.utc)
    since = datetime.fromisoformat(os.environ.get("POST_SINCE") or POST_SINCE)
    state = load_enc(STATE, {})
    if not cleanup and not gap_ok(state, now) and os.environ.get("FORCE_NOW") != "1" and not dry:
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
        if cleanup:
            return await cleanup_watermarks(c, ch, msgs, state, since, now, dry)
        while True:
            n_skip = len(state.get("skipped") or {})
            m = pick_next(msgs, state, since, now)
            if len(state.get("skipped") or {}) != n_skip and not dry:
                save_enc(STATE, state)
            if m is None:
                log("P:none"); return 0
            meta = enriched_meta(m.message or "")
            log(f"P:pick:{len(msgs)}")
            if dry:
                log("P:dry"); return 0
            tmp = os.path.join(tempfile.mkdtemp(), "v.mp4")
            await c.download_media(m, file=tmp)
            ok, why = await asyncio.to_thread(SQ.check_watermarks, tmp, True)
            if ok:
                break
            try: os.remove(tmp)
            except OSError: pass
            if why == "logo":
                await delete_watermarked(c, ch, m, state, now)
                continue
            save_enc(STATE, mark_failed(state, m.id, "watermark_unread", now))
            log("P:skip:watermark_unread")
            return 1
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
