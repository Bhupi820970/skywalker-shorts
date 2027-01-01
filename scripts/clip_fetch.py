#!/usr/bin/env python3
"""Fetch official scene clips listed in config/clip_requests.json -> 'sources' release + topic catalog.

Box:    python3 scripts/clip_fetch.py               (YouTube official channels + DM/Bilibili)
GitHub: python3 scripts/clip_fetch.py --no-youtube  (DailyMotion / Bilibili only; YouTube blocks GitHub)

Rules: official channels only, no fan reuploads/watermark farms, official SCENE clips only
(never trailers/teasers, even as fallback), 3+ clips per title, >=1080p (up to 4K), bitrate gate,
no re-encode, idempotent (done_ids + release asset check), retry with backoff, local files
deleted after upload. Never prints secrets.
"""
from __future__ import annotations
import argparse, json, os, re, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import overlay_guard  # noqa: E402
import scene_precheck  # noqa: E402
import clip_dupes  # noqa: E402
import clip_claims  # noqa: E402
import sourcing  # noqa: E402
try:
    import edit_ready  # noqa: E402  (BiBi t194u: edit needs checked at 1st)
except Exception:  # pragma: no cover
    edit_ready = None

GH_REPO = "Bhupi820970/skywalker-shorts"
IST = timezone(timedelta(hours=5, minutes=30))
REQ = Path(os.environ.get("CLIP_REQUESTS_FILE") or REPO / "config" / "clip_requests.json")
WISHLIST = REPO / "config" / "clip_wishlist.json"
STATUS = REPO / "config" / "clip_fetch_status.json"
CATALOG = REPO / "config" / "topic_catalog.json"
DENY = REPO / "config" / "clip_denylist.json"
WORK = Path(os.environ.get("CLIP_WORK", "/tmp/sky_clips"))
LOG = os.environ.get("CLIP_LOG")  # optional log file path
FMT = "bv*[height>=1080][height<=2160]+ba/b[height>=1080][height<=2160]"
# Highest res <=4K; at equal res prefer H.264 and then the highest bitrate. (26 Nov root cause: the old
# "vcodec:vp9" sort picked ~1000 kbps VP9 1080p streams although 2500-3600 kbps H.264 1080p existed, and the
# H.264-tuned bitrate gate then rejected 48 good official clips in one cycle.)
SORT = "res:2160,vcodec:h264,tbr,acodec:m4a"
# Bits needed for the same picture quality relative to H.264 (VP9/HEVC/AV1 compress better).
CODEC_FACTOR = {"h264": 1.0, "avc1": 1.0, "hevc": 0.7, "h265": 0.7, "vp9": 0.65, "vp09": 0.65, "av1": 0.55, "av01": 0.55}
SEARCH_N = int(os.environ.get("CLIP_SEARCH_N", "20"))  # YouTube results per query (was 10)
SEARCH_PAUSE_S = float(os.environ.get("CLIP_SEARCH_PAUSE_S", "2"))  # pacing between searches
TRAILER = re.compile(r"\b(trailer|teaser|promo|tv spot)\b", re.I)
JUNK = re.compile(r"(#shorts|\bedit\b|amv|status|whatsapp|4k\s*edit|compilation|scene pack|clip pack|"
                  r"hindi dubbed|1080p60 fan|slowed|reverb|lyrics|reaction|explained|recap|review)", re.I)
# Never fetch sexual / fan-service content or full episodes (piracy).
NSFW = re.compile(r"(nsfw|hentai|ecchi|fan ?service|lewd|sexy|nude|naked|bikini|lingerie|18\+|uncensored|erotic|"
                  r"full movie|full episode|torrent|leaked)", re.I)
ENGLISH = re.compile(r"(english|\beng\b|\bdub\b|dubbed)", re.I)
RATE_LIMIT = re.compile(r"(HTTP Error 429|Too Many Requests|confirm you.re not a bot|rate.?limit)", re.I)
_RL = {"hits": 0}
RL_MAX = int(os.environ.get("CLIP_RATE_LIMIT_MAX", "3"))


def log(msg: str) -> None:
    line = f"{datetime.now(IST):%Y-%m-%d %H:%M:%S} IST clip_fetch: {msg}"
    if not LOG:
        print(line, flush=True)
    else:
        with open(LOG, "a") as f:
            f.write(line + "\n")


def run(cmd, timeout=600, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def retry(fn, tries=3, base=8):
    for i in range(tries):
        try:
            r = fn()
            if r:
                return r
        except Exception as e:  # network / timeout
            log(f"retry {i + 1}/{tries}: {type(e).__name__}")
        time.sleep(base * (3 ** i))
    return None


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def denied_ids() -> set[str]:
    """Permanent fetch denylist (yt:<id> plus the bare id)."""
    ids: set[str] = set()
    try:
        for x in json.loads(DENY.read_text()).get("ids") or []:
            s = str(x).strip().lower()
            if not s:
                continue
            ids.add(s)
            bare = s.split(":", 1)[-1]
            if bare:
                ids.add(bare)
                ids.add(f"yt:{bare}")
    except Exception:
        pass
    return ids


def is_denied_clip(cid: str, url: str = "") -> bool:
    deny = denied_ids()
    tokens = [cid or "", url or ""]
    for token in tokens:
        s = str(token).strip().lower()
        if not s:
            continue
        if s in deny:
            return True
        bare = s.split(":", 1)[-1]
        if bare in deny or f"yt:{bare}" in deny:
            return True
        m = re.search(r"(?:v=|/youtu\.be/|/shorts/)([A-Za-z0-9_-]{6,})", s)
        if m and (m.group(1).lower() in deny or f"yt:{m.group(1).lower()}" in deny):
            return True
    return False


def official_set(req: dict) -> set[str]:
    chans = set(norm(c) for c in req.get("official_channels") or [])
    try:
        for lst in (json.loads((REPO / "config" / "source_catalog.json").read_text()).get("official_channels") or {}).values():
            chans |= {norm(c) for c in lst}
    except Exception:
        pass
    return {c for c in chans if len(c) >= 3 and not sourcing.is_logo_burn_channel(c)}


def is_official(entry: dict, chans: set[str]) -> bool:
    ch = norm(entry.get("channel") or entry.get("uploader") or "")
    return bool(ch) and any(ch == c or (len(c) >= 5 and c in ch) for c in chans)


def search(req: dict, youtube: bool) -> list[dict]:
    words = req.get("words") or req["slug"]
    off = int(req.get("_q_off") or 0)
    if off == 0:
        scene_q = [q for q in (req.get("search_queries") or []) if q and not TRAILER.search(q)][:6]
        if not scene_q:
            scene_q = [f"{words} {t} scene official clip" for t in (req.get("scene_types") or ["fight", "emotional", "aura"])]
        if (req.get("pillar") or "").lower() == "anime":
            # English audio only (BiBi t671u): look for the English dub first; foreign_audio() rejects Japanese tracks.
            scene_q = [f"{words} english dub scene", f"{words} english dub clip"] + scene_q[:4]
    else:
        # BiBi t189u: every new try searches DIFFERENT scenes of the title (same video is never taken twice).
        pool = scene_queries(words, req.get("pillar") or "")
        scene_q = [pool[(off + i) % len(pool)] for i in range(QUERIES_PER_TRY)]
    need = req.get("_need") or []
    if need:
        dub = " english dub" if (req.get("pillar") or "").lower() == "anime" else ""
        scene_q = [f"{words}{dub} {t}" for k in need for t in _NEED_Q[k][:2]] + scene_q[:2]
    prefixes = ([f"ytsearch{SEARCH_N}"] if youtube else []) + ["dmsearch5", "bilibilisearch3"]
    chans = official_set(req)
    found, seen = [], set()
    # 1) link mode: explicit official links in the request, X posts before YouTube.
    links = [u for u in (req.get("links") or []) if isinstance(u, str) and u.startswith("https://")]
    links.sort(key=lambda u: 0 if re.search(r"https://(www\.)?(x|twitter)\.com/", u) else 1)
    for u in links[:10]:
        if TRAILER.search(u) or sourcing.is_trailer_source(u) or u in seen:
            continue
        seen.add(u)
        m = re.search(r"(?:v=|youtu\.be/|/shorts/|/status/)([\w-]{6,})", u)
        pfx = "x" if re.search(r"(x|twitter)\.com/", u) else "yt"
        found.append({"id": f"{pfx}:{m.group(1) if m else u}", "url": u, "title": req.get("words") or req["slug"],
                      "kind": "scene", "channel": "link", "link": True})
    # 2) official X accounts for the title (before YouTube).
    try:
        for e in sourcing.search_official_x_entries({"words": words, "slug": req["slug"],
                                                     "official_channels": req.get("official_channels") or []},
                                                    limit=4):
            t = e.get("title") or ""
            if not e.get("url") or e["url"] in seen or TRAILER.search(t) or JUNK.search(t) or NSFW.search(t):
                continue
            seen.add(e["url"])
            found.append({"id": e.get("id") or f"x:{e['url']}", "url": e["url"], "title": t[:200],
                          "kind": "scene", "channel": e.get("channel") or e.get("handle") or "x", "x": True})
    except Exception as ex:
        log(f"{req.get('slug')}: x search skipped ({type(ex).__name__})")
    n_first = len(found)
    for q in scene_q:
        for pfx in prefixes:
            time.sleep(SEARCH_PAUSE_S)  # pace searches so YouTube does not rate-limit the box
            r = run(["yt-dlp", "--flat-playlist", "-J", "--no-warnings", *js_runtime_args(), *browser_cookie_args(), f"{pfx}:{q}"], timeout=90)
            if r.returncode != 0:
                continue
            try:
                entries = json.loads(r.stdout).get("entries") or []
            except Exception:
                continue
            for e in entries:
                vid, title = e.get("id"), e.get("title") or ""
                dur = e.get("duration") or 0
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                if sourcing._BAD_TITLE.search(title) or sourcing._WATERMARK_HINT.search(title) or JUNK.search(title) \
                        or NSFW.search(title):
                    continue
                if TRAILER.search(title) or sourcing.is_trailer_source(title):
                    continue  # never download trailers/teasers
                if dur and not (20 <= dur <= LONG_MAX_S):
                    continue  # long 30-40 min sources are split into <12 min parts after download
                if not is_official(e, chans):
                    continue
                # Jan 1 review: an official channel can still upload a different movie
                # (a Casper clip was saved under Spirited Away).
                required = req.get("required_title_terms") or []
                if required and not any(norm(term) in norm(title) for term in required if norm(term)):
                    continue
                ch = e.get("channel") or e.get("uploader") or ""
                if sourcing.is_logo_burn_channel(ch):
                    continue  # Crunchyroll / Muse / Ani-One burn a logo or subs
                url = e.get("webpage_url") or e.get("url") or ""
                if pfx.startswith("yt") and not url.startswith("http"):
                    url = f"https://www.youtube.com/watch?v={vid}"
                found.append({"id": f"{pfx[:2]}:{vid}", "url": url, "title": title, "kind": "scene",
                              "channel": ch})
    head, rest = found[:n_first], found[n_first:]
    # Prefer the strongest recently producing kinds: real scenes over promotional material.
    rest = [c for c in rest if not re.search(r"\b(behind the scenes|audition|day one on set|world premiere|ending theme)\b",
                                            c.get("title") or "", re.I)]
    eng = bool(req.get("prefer_english"))
    rest.sort(key=lambda c: (sourcing.channel_preference(c.get("channel") or ""),
                             0 if not eng or ENGLISH.search(c.get("title") or "") else 1))
    return head + rest


# ---- BiBi t189u: never retake a used video; try another scene, then another title (all pillars) ----
QUERIES_PER_TRY = 4
EMPTY_TRIES_REST = 3          # 3 empty tries in a row -> the title rests
REST_DAYS = 14
FALLBACK_TITLES = int(os.environ.get("CLIP_FALLBACK_TITLES", "15"))
DROPPED = REPO / "config" / "dropped_titles.json"
TRIES: dict = {}

_SCENES = {
    "anime": ["english dub fight scene", "english dub emotional scene", "english dub funny scene",
              "english dub best moment", "english dub final battle", "english dub iconic scene",
              "english dub speech", "english dub argument scene", "dub clip", "english dub training scene"],
    "cartoon": ["funny scene", "best scene", "emotional scene", "official clip", "best moments",
                "iconic scene", "argument scene", "chase scene", "ending scene", "movie clip"],
    "series": ["best scene", "fight scene", "emotional scene", "season clip", "official clip",
               "confrontation scene", "funny moments", "iconic scene", "speech scene", "finale scene"],
    "movie": ["best scene", "fight scene", "emotional scene", "final scene", "confrontation scene",
              "funny scene", "iconic scene", "chase scene", "speech scene", "argument scene",
              "movie clip", "official clip"],
}


def scene_queries(words: str, pillar: str) -> list[str]:
    p = (pillar or "").lower()
    key = "anime" if p == "anime" else "cartoon" if p == "cartoon" else "series" if p in ("series", "webseries", "tv") else "movie"
    return [f"{words} {t}" for t in _SCENES[key]]


def dropped_titles() -> set[str]:
    try:
        return {norm(x) for x in json.loads(DROPPED.read_text()).get("slugs") or []}
    except Exception:
        return set()


def resting(slug: str, now: datetime) -> str | None:
    u = (TRIES.get(slug) or {}).get("rest_until")
    if u and u > now.strftime("%Y-%m-%dT%H:%M:%SZ"):
        return u
    return None


def note_try(slug: str, got: int, now: datetime) -> None:
    t = TRIES.setdefault(slug, {})
    t["q"] = int(t.get("q") or 0) + QUERIES_PER_TRY   # next try searches other scenes
    t["last"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if got:
        t["empty"] = 0
        t.pop("rest_until", None)
        return
    t["empty"] = int(t.get("empty") or 0) + 1
    if t["empty"] >= EMPTY_TRIES_REST:
        t["empty"] = 0
        t["rest_until"] = (now + timedelta(days=REST_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        log(f"{slug}: {EMPTY_TRIES_REST} empty tries in a row; title rests {REST_DAYS} days, other titles go first")


def fallback_requests(reqs: list[dict], drop: set[str]) -> list[dict]:
    """Other catalog titles (anime, cartoon, series, movie) when the request list runs dry."""
    have = {norm(r.get("slug") or "") for r in reqs}
    try:
        items = json.loads(CATALOG.read_text()).get("items") or []
        bl = set(norm(x) for x in (json.loads((REPO / "config" / "release_title_blocklist.json").read_text()).get("titles") or {}))
    except Exception:
        return []
    out = []
    for t in items:
        sl = t.get("slug") or ""
        if not sl or norm(sl) in have or norm(sl) in drop or norm(sl) in bl:
            continue
        have.add(norm(sl))
        out.append({"slug": sl, "pillar": t.get("pillar") or "movie", "words": t.get("words") or sl.upper(),
                    "hook": t.get("hook") or "", "title": t.get("title") or "", "market": t.get("market") or "US/UK",
                    "official_channels": t.get("official_channels") or [], "fallback": True, "_q_off": 1})
    out.sort(key=lambda r: (TRIES.get(r["slug"]) or {}).get("last") or "")
    return out


def discovery_requests(reqs: list[dict], drop: set[str]) -> list[dict]:
    """BiBi t191u: new titles found by discover.yml (GitHub is blocked by YouTube's bot check there)
    are downloaded here on the box, through every clip gate."""
    try:
        d = json.loads((REPO / "config" / "discover_status.json").read_text())
    except Exception:
        return []
    have = {norm(r.get("slug") or "") for r in reqs}
    by: dict[str, dict] = {}
    for c in (d.get("needs_box_sample") or []) + (d.get("accepted") or []):
        sl, url = c.get("slug") or "", c.get("url") or ""
        if not sl or not url.startswith("https://") or norm(sl) in have or norm(sl) in drop or norm(sl).startswith("gta"):
            continue
        if TRAILER.search(c.get("title") or "") or sourcing.is_trailer_source(url):
            continue
        r = by.setdefault(sl, {"slug": sl, "pillar": c.get("pillar") or "movie", "words": c.get("words") or sl.upper(),
                               "hook": c.get("hook") or "", "official_channels": [], "links": [], "discovered": True})
        if c.get("channel") and c["channel"] not in r["official_channels"]:
            r["official_channels"].append(c["channel"])
        if url not in r["links"]:
            r["links"].append(url)
    return list(by.values())


# ---- BiBi t194u: every edit need is checked at 1st ----
KINDS_FILE = REPO / "config" / "clip_kinds.json"
PRECUT_DIR = Path(os.environ.get("SKY_PRECUT_DIR", "/workspace/sky_box/precut"))
KINDS: dict = {}
NEW_KINDS: dict = {}
_NEED_Q = {"talk": ["conversation scene", "dialogue scene", "argument scene"],
           "action": ["fight scene", "action scene", "chase scene"]}


def load_kinds() -> None:
    try:
        KINDS.update(json.loads(KINDS_FILE.read_text()).get("assets") or {})
    except Exception:
        pass
    if edit_ready is None or not PRECUT_DIR.is_dir():
        return
    for f in PRECUT_DIR.glob("*.speech.json"):
        a = f.name[: -len(".speech.json")] + ".mp4"
        if a in KINDS:
            continue
        try:
            d = json.loads(f.read_text())
            KINDS[a] = d.get("kind") if "kind" in d else (edit_ready.clip_kind(d)[0] or "junk")
        except Exception:
            pass


def title_needs(slug: str, have: set[str], blocked: set[str] | None) -> list[str]:
    """Which clip kinds this title still lacks among its unposted clips ([] = edit-ready or unknown)."""
    mine = [a for a in have if a.startswith(f"{slug}_scene") and a.endswith(".mp4") and not (blocked and a in blocked)]
    ks = {KINDS.get(a) for a in mine if KINDS.get(a)}
    if not ks:
        return [] if not mine else ["talk", "action"] if all(KINDS.get(a) == "junk" for a in mine) else []
    return [k for k in ("talk", "action") if k not in ks]


PART_MAX_S = 11 * 60 + 30   # each part stays under 12 min
LONG_MAX_S = 45 * 60         # 30-40 min videos become 3-4 parts


def part_plan(dur: float, part_max: float | None = None) -> list[tuple[float, float]]:
    """Equal (start, length) parts, each < 12 min. Nothing is dropped: parts cover the whole video."""
    part_max = part_max or PART_MAX_S
    if dur <= part_max:
        return [(0.0, dur)]
    n = int(-(-dur // part_max))
    step = dur / n
    return [(round(i * step, 3), round(step if i < n - 1 else dur - i * step, 3)) for i in range(n)]


def split_long(src: Path, dur: float, names: list[str]) -> list[Path]:
    """Stream-copy a long source into parts (no re-encode, no crop). Returns part paths."""
    plan = part_plan(dur)
    if len(plan) == 1:
        return [src]
    full = src.with_name(src.stem + ".full" + src.suffix)  # part 1 may reuse the source's name
    src.replace(full)
    out = []
    for (st, ln), name in zip(plan, names):
        dst = src.parent / name
        r = run(["ffmpeg", "-y", "-v", "error", "-ss", f"{st:.3f}", "-i", str(full), "-t", f"{ln:.3f}",
                 "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero",
                 "-movflags", "+faststart", str(dst)], timeout=900)
        if r.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
            out.append(dst)
    full.unlink(missing_ok=True)
    return out


def foreign_audio(p: Path) -> str | None:
    """BiBi Dec 8 (t671u): English audio only (anime = English dub). Japanese/other-language speech -> reject."""
    try:
        import dialogue
        info = dialogue.audio_language(p)
    except Exception as e:  # checker crash must not block fetching; the render's whisper pass still rejects it
        log(f"audio language check error {type(e).__name__}")
        return None
    if dialogue.is_foreign_speech(info, min_words=12) and info.get("prob", 0) >= 0.5:
        return f"non-English audio ({info['language']} {info['prob']:.2f}); need English dub"
    return None


def probe(p: Path) -> dict:
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height,codec_name,bit_rate:format=duration,bit_rate,size", "-of", "json", str(p)], timeout=60)
    d = json.loads(r.stdout or "{}")
    s = (d.get("streams") or [{}])[0]
    f = d.get("format") or {}
    dur = float(f.get("duration") or 0)
    kbps = int(s.get("bit_rate") or 0) // 1000 or (int(f.get("size") or 0) * 8 // max(dur, 1) // 1000)
    return {"w": int(s.get("width") or 0), "h": int(s.get("height") or 0), "codec": s.get("codec_name"),
            "kbps": int(kbps), "dur": dur}


def quality_ok(m: dict) -> str | None:
    short = min(m["w"], m["h"])
    if short < 1080:
        return f"{m['w']}x{m['h']} below 1080p"
    factor = CODEC_FACTOR.get(str(m.get("codec") or "").lower(), 1.0)
    need = int(1300 * factor * ((m["w"] * m["h"]) / 2_073_600) ** 0.75)
    if m["kbps"] and m["kbps"] < need:
        return f"low bitrate {m['kbps']}kbps < {need}"
    if m["dur"] < 15:
        return f"too short {m['dur']:.0f}s"
    return None


def browser_cookie_args() -> list[str]:
    """Box only, opt-in: SKY_YTDLP_BROWSER=chrome:/path/to/profile lets yt-dlp read the box browser's
    YouTube / X login for this download. Cookies stay in the browser profile; they are never copied into
    the repo, a release, a log or a manifest. Never set this on GitHub runners."""
    b = (os.environ.get("SKY_YTDLP_BROWSER") or "").strip()
    if not b or b.startswith("-") or any(ch in b for ch in ";|&`$\n"):
        return []
    return ["--cookies-from-browser", b]


def js_runtime_args() -> list[str]:
    """Box only: SKY_YTDLP_JS_RUNTIME (e.g. deno:$HOME/.deno/bin/deno) so yt-dlp can
    solve YouTube n-challenges and select 1080p+ formats. Safe no-op when unset."""
    r = (os.environ.get("SKY_YTDLP_JS_RUNTIME") or "").strip()
    if not r:
        p = Path.home() / ".deno" / "bin" / "deno"
        if p.is_file() and os.access(p, os.X_OK):
            r = f"deno:{p}"
    if not r or r.startswith("-") or any(ch in r for ch in ";|&`$\n"):
        return []
    return ["--js-runtimes", r]


def download(url: str, dest: Path) -> bool:
    for f in WORK.glob(dest.stem + "*"):
        f.unlink(missing_ok=True)
    cmd = ["yt-dlp", "--no-playlist", "--remote-components", "ejs:github", "-f", FMT, "-S", SORT,
           "--merge-output-format", "mp4", "-o", str(dest), "--no-warnings", "--no-part",
           *js_runtime_args(), *browser_cookie_args(), url]
    r = run(cmd, timeout=2400)  # long 30-40 min sources need time
    ok = r.returncode == 0 and dest.exists() and dest.stat().st_size > 1_000_000
    if not ok and RATE_LIMIT.search((r.stderr or "") + (r.stdout or "")):
        _RL["hits"] += 1  # YouTube/X throttled this IP: stop hammering (it only gets worse)
    elif ok:
        _RL["hits"] = 0
    return ok


def rate_limited() -> bool:
    return _RL["hits"] >= RL_MAX


def fresh_scene_count(slug: str, have: set[str], blocked: set[str] | None) -> int:
    """Scene clips of this title on the release that were never posted (posted_history)."""
    mine = [x for x in have if x.startswith(f"{slug}_scene")]
    if blocked is None:
        return len(mine)
    return sum(1 for x in mine if x.lower() not in blocked)


def posted_blocked() -> set[str] | None:
    """Clips that do not count as fresh: posted/reserved ones AND quarantined ones
    (config/release_asset_blocklist.json: logo, non-English audio, ...). Without the quarantine a
    title whose 4 clips were all blocked (JJK, Japanese audio) looked "done" and was never refilled,
    while every render of it failed with "act 2 flashback needs another clip"."""
    try:
        import title_swap
        quarantined = {c.lower() for c in title_swap.release_asset_blocklist(REPO)}
    except Exception:
        quarantined = set()
    try:
        import posted_history
        return {c.lower() for c in posted_history.blocked_clips(REPO, reserved=True)} | quarantined
    except Exception:
        return quarantined or None


def release_assets() -> set[str]:
    r = run(["gh", "release", "view", "sources", "-R", GH_REPO, "--json", "assets", "-q", ".assets[].name"], timeout=120)
    if r.returncode != 0:
        return set()
    try:   # BiBi t115u: posted clips deleted from the release stay "taken" (name never reused, never re-fetched)
        dead = set(json.loads((REPO / "config" / "deleted_sources.json").read_text()).get("assets") or [])
    except Exception:
        dead = set()
    return set(r.stdout.split()) | dead


def upload(p: Path) -> bool:
    r = run(["gh", "release", "upload", "sources", str(p), "-R", GH_REPO], timeout=1800)
    if r.returncode != 0 and "already exists" in (r.stderr or ""):
        return True
    return r.returncode == 0


def apply_records(records: list[dict], who: str, requests_done: list[str]) -> None:
    """Merge uploaded clips into topic_catalog + status (re-read from disk so it is rebase-safe)."""
    cat = json.loads(CATALOG.read_text())
    items = cat.setdefault("items", [])
    by = {t["slug"]: t for t in items}
    for rec in records:
        req = rec["req"]
        t = by.get(req["slug"])
        if t is None:
            tags = [norm(x) for x in (req.get("tags") or [])][:8] or [req["slug"], "edit", "shorts"]
            hook = req.get("hook") or f"Watch {req.get('words', '').title()}"
            t = {"slug": req["slug"], "pillar": req.get("pillar", "hollywood"), "words": req.get("words", req["slug"].upper()),
                 "hook": hook, "title": req.get("title") or f"{hook} | {req.get('words', '').title()} | #edit",
                 "description": f"{hook}. From official {req.get('words', '').title()} clips. Edit by Skywalker.\n"
                                "Source: official studio/distributor clip. All rights to the film/series belong to their owners; short commentary edit.\n"
                                + " ".join("#" + x for x in ["edit", "shorts"] + tags[:3]),
                 "tags": tags, "market": req.get("market", "US/UK"), "source_url": rec["url"],
                 "scene_assets": [], "content_kind": "best scene", "added_by": f"clip_fetch:{who}"}
            if req.get("category"):
                t["category"] = req["category"]
            items.append(t)
            by[t["slug"]] = t
        if rec["kind"] == "trailer" or sourcing.is_trailer_source(rec.get("asset") or rec.get("title") or ""):
            continue  # never index trailers
        if rec["asset"] not in (t.get("scene_assets") or []):
            t.setdefault("scene_assets", []).append(rec["asset"])
        t["content_kind"] = "best scene"
    CATALOG.write_text(json.dumps(cat, indent=2, ensure_ascii=False) + "\n")
    register_pool([r for r in records if (r.get("req") or {}).get("refill")], by)
    st = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = st.setdefault(who, {})
    s["last_run_at"] = now
    if records:
        s["last_upload_at"] = now
    done = set(st.get("done_ids") or []) | {r["id"] for r in records}
    st["done_ids"] = sorted(done)[-3000:]
    if TRIES:
        st["title_tries"] = TRIES
    if KINDS:
        try:
            kd = json.loads(KINDS_FILE.read_text())
        except Exception:
            kd = {"note": "1st edit-ready gate (BiBi t194u): talk = act 1 conversation clip, action = act 2 montage clip.",
                  "assets": {}}
        kd.setdefault("assets", {}).update({a: k for a, k in KINDS.items() if k})
        KINDS_FILE.write_text(json.dumps(kd, indent=1, sort_keys=True) + "\n")
    st["clips"] = (st.get("clips") or [])[-400:] + [{k: r[k] for k in ("asset", "id", "title", "channel", "kind", "res", "kbps")} | {"by": who, "at": now} for r in records]
    STATUS.write_text(json.dumps(st, indent=1, ensure_ascii=False) + "\n")


POOL = REPO / "config" / "backup_pool.json"
REL_URL = f"https://github.com/{GH_REPO}/releases/download/sources/"


def register_pool(records: list[dict], topics: dict) -> None:
    """Refill clips also feed backup stock: add/extend the backup-<slug> pool topic."""
    if not records:
        return
    try:
        pool = json.loads(POOL.read_text())
    except Exception:
        pool = {"items": []}
    items = pool.setdefault("items", [])
    by = {b.get("id"): b for b in items}
    for rec in records:
        asset = rec.get("asset") or ""
        if not asset or sourcing.is_trailer_source(asset):
            continue
        slug = rec["req"]["slug"]
        t = topics.get(slug) or {}
        b = by.get(f"backup-{slug}")
        if b is None:
            b = {"id": f"backup-{slug}", "pillar": t.get("pillar") or rec["req"].get("pillar") or "anime",
                 "source_url": rec.get("url") or t.get("source_url") or "", "fallback_mp4": [], "template": "whitebar",
                 "hook": t.get("hook") or rec["req"].get("hook") or "", "words": t.get("words") or rec["req"].get("words") or slug.upper(),
                 "title": t.get("title") or rec["req"].get("title") or "", "description": t.get("description") or "",
                 "tags": t.get("tags") or [slug, "edit", "shorts"], "target_dur": 26,
                 "market": t.get("market") or "US/UK", "fallback_release": "sources", "fallback_asset": asset,
                 "content_kind": "best scene", "scene_assets": [], "added_by": "footage_refill"}
            if t.get("category") or rec["req"].get("category"):
                b["category"] = t.get("category") or rec["req"].get("category")
            items.append(b)
            by[b["id"]] = b
        if asset not in (b.get("scene_assets") or []):
            b.setdefault("scene_assets", []).append(asset)
        url = REL_URL + asset
        if url not in (b.get("fallback_mp4") or []):
            b.setdefault("fallback_mp4", []).append(url)
    POOL.write_text(json.dumps(pool, indent=2, ensure_ascii=False) + "\n")


def _merge_fingerprints(fp_db: dict | None) -> list[str]:
    """Write this run's clip fingerprints on top of the freshly reset repo copy."""
    if not fp_db:
        return []
    cur = clip_dupes.load()
    cur.setdefault("clips", {}).update(fp_db.get("clips") or {})
    clip_dupes.save(cur)
    return [str(clip_dupes.FP_FILE)]


def commit(records, who, done, push: bool, fp_db: dict | None = None) -> None:
    if not push:
        apply_records(records, who, done)
        _merge_fingerprints(fp_db)
        return
    for i in range(5):
        run(["git", "fetch", "-q", "origin", "main"], timeout=120)
        run(["git", "reset", "-q", "--hard", "origin/main"], timeout=60)
        apply_records(records, who, done)
        run(["git", "add", str(CATALOG), str(STATUS), str(POOL), *_merge_fingerprints(fp_db),
             *([str(KINDS_FILE)] if KINDS_FILE.exists() else [])])
        msg = f"clips({who}): +{len(records)} official clip(s) " + ",".join(sorted({r['req']['slug'] for r in records}))[:120]
        c = run(["git", "-c", "user.name=skywalker-clips", "-c", "user.email=actions@users.noreply.github.com",
                 "commit", "-q", "-m", msg])
        if c.returncode != 0:
            return
        if run(["git", "push", "-q", "origin", "HEAD:main"], timeout=120).returncode == 0:
            log(f"committed: {msg}")
            return
        time.sleep(5 * (i + 1))
    log("WARN: index commit failed after retries (clips are on release; next run re-adds)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-youtube", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="max requests (0 = all)")
    ap.add_argument("--per-title", type=int, default=0)
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--start-at", type=int, default=0,
                    help="extra downloaders start this many titles down the list, so they work on other titles")
    ap.add_argument("--slugs", default="", help="comma-separated slugs to fetch (default: all requests)")
    a = ap.parse_args()
    who = "github" if a.no_youtube else "box"
    if not REQ.exists():
        log("no config/clip_requests.json; nothing to do")
        return 0
    doc = json.loads(REQ.read_text())
    reqs = doc.get("requests") or []
    # Hand-verified wishlist (clean official channels, explicit links) rides along with the daily
    # Gemini requests, which only ask for a handful of titles. Wishlist titles go first.
    if REQ.resolve() == (REPO / "config" / "clip_requests.json").resolve() and WISHLIST.exists():
        try:
            have_slugs = {norm(r.get("slug") or "") for r in reqs}
            wl = [r for r in (json.loads(WISHLIST.read_text()).get("requests") or [])
                  if r.get("slug") and norm(r["slug"]) not in have_slugs]
            reqs = wl + reqs
        except Exception as e:
            log(f"wishlist skipped ({type(e).__name__})")
    try:  # BiBi Dec 8: never download Hindi/Indian titles, whichever file asked for them
        import english_only
        reqs = english_only.keep_english(reqs)
    except Exception:
        pass
    st0 = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    TRIES.update(st0.get("title_tries") or {})
    drop = dropped_titles()
    reqs = [r for r in reqs if norm(r.get("slug") or "") not in drop]
    if not a.slugs and REQ.resolve() == (REPO / "config" / "clip_requests.json").resolve():
        reqs = reqs + discovery_requests(reqs, drop)
        fb = fallback_requests(reqs, drop)
        try:
            import english_only
            fb = english_only.keep_english(fb)
        except Exception:
            pass
        reqs = reqs + fb[:FALLBACK_TITLES]
    if a.slugs:
        want = {norm(s) for s in a.slugs.split(",") if s.strip()}
        reqs = [r for r in reqs if norm(r.get("slug") or "") in want]
    if a.start_at and reqs:
        k = a.start_at % len(reqs)
        reqs = reqs[k:] + reqs[:k]
    if a.limit:
        reqs = reqs[: a.limit]
    per = a.per_title or int(doc.get("max_clips_per_title") or 5)
    per = max(per, 3)  # always grab 3-5 official scene clips per title when they exist
    st = json.loads(STATUS.read_text()) if STATUS.exists() else {}
    done_ids = set(st.get("done_ids") or [])
    load_kinds()
    have = retry(release_assets, 3, 5) or set()
    blocked = posted_blocked()
    fp_db, fp_dirty = clip_dupes.load(), False
    WORK.mkdir(parents=True, exist_ok=True)
    total, fails = 0, 0
    for req in reqs:
        slug = req.get("slug")
        if not slug:
            continue
        if rate_limited():
            log(f"{slug}: source rate-limited ({_RL['hits']} throttled downloads); stopping this run")
            break
        # Count only UNPOSTED clips: a title whose clips were all posted needs new scenes.
        need = title_needs(slug, have, blocked)
        if fresh_scene_count(slug, have, blocked) >= per and not need:
            log(f"{slug}: already has {per}+ unposted edit-ready clips (talk + action); request done")
            continue
        if need:
            log(f"{slug}: edit still needs a {' + '.join(need)} clip; searching for it")
            req = dict(req, _need=need)
        now = datetime.now(timezone.utc)
        if not a.slugs and resting(slug, now):
            log(f"{slug}: resting till {resting(slug, now)} (no new scenes found); next title")
            continue
        q = int((TRIES.get(slug) or {}).get("q") or 0)
        if q:
            req = dict(req, _q_off=q)
        try:
            cands = retry(lambda: search(req, not a.no_youtube) or None, 2, 10) or []
        except Exception as e:
            log(f"{slug}: search error {type(e).__name__}; next title")
            fails += 1
            continue
        got, records, scenes = 0, [], 0
        for c in cands:
            if got >= per or rate_limited():
                break
            if c["id"] in done_ids or is_denied_clip(c.get("id") or "", c.get("url") or ""):
                continue
            if c["kind"] == "trailer" or TRAILER.search(c.get("title") or "") or sourcing.is_trailer_source(c.get("url") or ""):
                continue  # never download trailers
            # BiBi t679u: several downloaders run together; one video is fetched by ONE of them only
            if not clip_claims.claim_video(c["id"]):
                log(f"{slug}: {c['id']} taken/finished by another downloader; next source")
                continue
            n = 1
            while f"{slug}_scene{n}_h264.mp4" in have:
                n += 1
            asset = f"{slug}_scene{n}_h264.mp4"
            dest = WORK / asset
            stems = [Path(asset).stem]
            try:
                ok = retry(lambda: download(c["url"], dest), 2, 15)
                if not ok:
                    log(f"{slug}: download failed {c['id']}; next source")
                    continue
                m0 = probe(dest)
                names, k = [], n
                for _ in part_plan(m0["dur"]):
                    while f"{slug}_scene{k}_h264.mp4" in have or f"{slug}_scene{k}_h264.mp4" in names:
                        k += 1
                    names.append(f"{slug}_scene{k}_h264.mp4")
                stems = [Path(x).stem for x in names] + stems
                parts = split_long(dest, m0["dur"], names) if len(names) > 1 else [dest]
                if len(parts) > 1:
                    log(f"{slug}: long source {m0['dur'] / 60:.0f} min split into {len(parts)} parts (<12 min each)")
                up = 0
                for part in parts:
                    m = probe(part) if part != dest else m0
                    bad = quality_ok(m)
                    if not bad:
                        bad = overlay_guard.clip_reason(part)
                        bad = f"{bad}; skip, do not crop" if bad else None
                    if not bad:
                        try:
                            good, sinfo = scene_precheck.check(part)
                        except Exception as e:  # unchecked clip never goes in the pool (BiBi: clean clips only)
                            good, sinfo = False, {"reason": f"precheck error {type(e).__name__}: {str(e)[:120]}"}
                        bad = None if good else sinfo["reason"]
                        if not bad:
                            # same scene already on the release (other channel / other cut) -> never again
                            dup = clip_dupes.find_duplicate(sinfo.get("phash") or [], fp_db)
                            bad = f"same scene as {dup} (already have / posted)" if dup else None
                    if not bad:
                        bad = foreign_audio(part)
                    kind = "unknown"
                    if not bad and edit_ready is not None:
                        kind, why = edit_ready.check(part)
                        bad = f"not usable for the edit: {why}" if why else None
                    if not bad:
                        # other downloaders' clips from this run (not in our fp snapshot yet)
                        dup = clip_dupes.find_duplicate(sinfo.get("phash") or [], clip_claims.shared_fingerprints())
                        bad = f"same scene as {dup} (another downloader just uploaded it)" if dup else None
                    if bad:
                        log(f"{slug}: reject {c['id']} {part.name} ({bad})")
                        continue
                    have |= retry(release_assets, 2, 5) or set()
                    final = clip_claims.reserve_name(slug, have, part.name)
                    if final != part.name:   # number taken by another downloader meanwhile
                        newp = part.with_name(final)
                        part.rename(newp)
                        stems.append(newp.stem)
                        part = newp
                    if not retry(lambda: upload(part), 3, 10):
                        clip_claims.release_name(part.name)
                        log(f"{slug}: upload failed {part.name}; next part")
                        continue
                    clip_claims.name_uploaded(part.name, sinfo.get("phash") or [])
                    have.add(part.name)
                    if kind != "unknown":
                        KINDS[part.name] = NEW_KINDS[part.name] = kind
                    clip_dupes.record(fp_db, part.name, sinfo.get("phash") or [])
                    fp_dirty = True
                    up += 1
                    records.append({"req": req, "id": c["id"], "url": c["url"], "title": c["title"][:120],
                                    "channel": c["channel"], "kind": c["kind"], "asset": part.name,
                                    "res": f"{m['w']}x{m['h']}", "kbps": m["kbps"]})
                    log(f"{slug}: uploaded {part.name} {m['w']}x{m['h']} {m['codec']} {m['kbps']}kbps [{c['kind']}/{kind}] {c['channel']}: {c['title'][:60]}")
                done_ids.add(c["id"])
                clip_claims.finish_video(c["id"])
                if up:
                    got += 1
                    scenes += c["kind"] == "scene"
            except Exception as e:
                log(f"{slug}: error {type(e).__name__} on {c['id']}; next source")
            finally:
                for stem in set(stems):
                    for f in WORK.glob(stem + "*"):
                        f.unlink(missing_ok=True)
        if records or not rate_limited():   # a throttled run is not the title's fault
            note_try(slug, len(records), datetime.now(timezone.utc))
        if records:
            commit(records, who, [], push=not a.no_push, fp_db=fp_db if fp_dirty else None)
            fp_dirty = False
            total += len(records)
        else:
            log(f"{slug}: no official >=1080p clip found ({len(cands)} candidates)")
    commit([], who, [], push=not a.no_push)  # heartbeat (last_run_at)
    log(f"done: uploaded {total} clip(s) from {len(reqs)} request(s) ({who})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
