"""OpenSubtitles REST API v1 helper (multi-key, fail-safe, data only).
English subtitles for a plan title / year / season / episode -> [(start_sec, end_sec, text), ...].
Rotates to the next key on 401/403/406/429 or quota errors. Never raises; logs only short opaque codes
(OS:ok, OS:miss, OS:rot, OS:w:...) - never keys, titles, URLs or ids."""
import os, re, json, urllib.request, urllib.parse, urllib.error

API = "https://api.opensubtitles.com/api/v1/"
UA = "EditFactory v1.0"
MAX_BYTES = 6 * 2**20
_DEAD = set()          # keys that hit auth/quota errors this process (skipped afterwards)

def _log(code):
    try:
        from common import log; log(code)
    except Exception:
        pass

def keys():
    out = []
    # BiBi Dec 21: OPENSUBTITLES_API_KEY, then _2 .. _5 (old _1 name still read)
    for name in ["OPENSUBTITLES_API_KEY", "OPENSUBTITLES_API_KEY_1"] + [f"OPENSUBTITLES_API_KEY_{i}" for i in range(2, 6)]:
        v = (os.environ.get(name) or "").strip()
        if v and v not in out: out.append(v)
    return out

class _Quota(Exception): pass

def _req(url, key, data=None, timeout=25):
    h = {"Api-Key": key, "User-Agent": UA, "Accept": "application/json"}
    if data is not None: h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(MAX_BYTES).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 406, 429): raise _Quota()
        body = ""
        try: body = e.read(2000).decode("utf-8", "replace").lower()
        except Exception: pass
        if "quota" in body or "limit" in body: raise _Quota()
        raise

def _https_ok(link):
    try:
        u = urllib.parse.urlparse(str(link))
        host = (u.hostname or "").lower()
        return u.scheme == "https" and (host == "opensubtitles.com" or host.endswith(".opensubtitles.com")
                                        or host == "opensubtitles.org" or host.endswith(".opensubtitles.org"))
    except Exception:
        return False

def _fetch(link, timeout=40):
    if not _https_ok(link): raise ValueError("link")
    with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": UA}), timeout=timeout) as r:
        return r.read(MAX_BYTES)

def _int(x):
    try: return int(x)
    except Exception: return None

def meta(plan, k=None):
    """-> (title, year, season, episode) for one source key."""
    title = re.sub(r"\s+", " ", str(plan.get("title") or "")).strip()
    year = _int(plan.get("year"))
    season = _int(plan.get("season")); episode = None
    srcs = plan.get("sources") if isinstance(plan.get("sources"), list) else []
    s = next((x for x in srcs if isinstance(x, dict) and str(x.get("id")) == str(k)), None)
    if s:
        season = _int(s.get("season")) if s.get("season") is not None else season
        episode = _int(s.get("episode"))
    eps = [_int(e) for e in (plan.get("episodes") or []) if _int(e) is not None]
    if episode is None and k is not None and str(k).isdigit() and (season is not None or int(k) in eps):
        episode = int(k)
    if episode is None and len(eps) == 1:
        episode = eps[0]
    if episode is not None and season is None:
        season = 1
    return title, year, season, episode

def pick(items, season=None, episode=None, year=None):
    """rank results: exact season+episode first, then year match, non-hearing-impaired, download count."""
    best = None
    for it in items or []:
        a = (it or {}).get("attributes") or {}
        files = a.get("files") or []
        if not files or not files[0].get("file_id"): continue
        if str(a.get("language") or "en").lower() not in ("en", "eng"): continue
        fd = a.get("feature_details") or {}
        exact = 1
        if episode is not None:
            se, ep = _int(fd.get("season_number")), _int(fd.get("episode_number"))
            exact = 1 if (ep == episode and (season is None or se in (season, None))) else 0
        yr = 1 if (year is None or _int(fd.get("year")) in (year, None)) else 0
        score = (exact, yr, 0 if a.get("hearing_impaired") else 1, 0 if a.get("foreign_parts_only") else 1,
                 _int(a.get("download_count")) or 0)
        if best is None or score > best[0]: best = (score, files[0]["file_id"])
    if best is None or best[0][0] == 0: return None
    return best[1]

_TAG = re.compile(r"\{[^}]*\}|<[^>]+>")
_TIME = re.compile(r"(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,3}):(\d{2}):(\d{2})[,.](\d{1,3})")

def parse_srt(raw):
    if isinstance(raw, bytes):
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try: txt = raw.decode(enc); break
            except Exception: continue
        else: txt = raw.decode("utf-8", "replace")
    else:
        txt = str(raw)
    txt = txt.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    out = []
    for blk in re.split(r"\n\s*\n", txt):
        lines = blk.strip("\n").split("\n")
        ti = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if ti is None: continue
        m = _TIME.search(lines[ti])
        if not m: continue
        g = [int(x) for x in m.groups()]
        a = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / (10 ** len(m.group(4)))
        b = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / (10 ** len(m.group(8)))
        t = " ".join(x.strip() for x in lines[ti + 1:] if x.strip())
        t = _TAG.sub("", t).replace("\\N", " ").replace("\\n", " ")
        t = re.sub(r"\s+", " ", t).strip()
        if t and b >= a: out.append((a, b, t))
    out.sort(key=lambda x: x[0])
    return out

def fetch_subs(plan, k=None):
    """-> [(start, end, text), ...] or [] (miss / no keys / all keys failed). Never raises."""
    try:
        ks = [x for x in keys() if x not in _DEAD]
        if not ks: return []
        title, year, season, episode = meta(plan, k)
        if not title: return []
        q = {"query": title, "languages": "en"}
        if year: q["year"] = year
        if episode is not None:
            q["season_number"] = season; q["episode_number"] = episode; q["type"] = "episode"
        for i, key in enumerate(ks):
            try:
                r = _req(API + "subtitles?" + urllib.parse.urlencode(q), key)
                fid = pick(r.get("data"), season, episode, year)
                if fid is None and year:      # year in plan may differ from release year: retry without year
                    q2 = {x: y for x, y in q.items() if x != "year"}
                    r = _req(API + "subtitles?" + urllib.parse.urlencode(q2), key)
                    fid = pick(r.get("data"), season, episode, None)
                if fid is None:
                    _log("OS:miss"); return []
                d = _req(API + "download", key, data=json.dumps({"file_id": fid}).encode())
                if d.get("remaining") is not None and _int(d.get("remaining")) == 0: _DEAD.add(key)
                L = parse_srt(_fetch(d.get("link")))
                if len(L) < 5:
                    _log("OS:miss"); return []
                _log("OS:ok"); return L
            except _Quota:
                _DEAD.add(key); _log("OS:rot"); continue
            except Exception as e:
                _log(f"OS:w:{type(e).__name__}"); return []
        _log("OS:w:allkeys"); return []
    except Exception as e:
        _log(f"OS:w:{type(e).__name__}"); return []
