"""Free, no-key English subtitle download (BiBi Dec 21, layer 3 after embedded + OpenSubtitles API keys).

title / year (+ season / episode) -> IMDb id (public suggestion feed) -> real English .srt from
  1) the public OpenSubtitles REST mirror (movies + episodes, gzip .srt, no key)
  2) a public YIFY subtitle site (movies, zip with .srt)
Every file is parsed and checked (>= 50 timed English cues, sane times, ads removed). Never raises; logs only
short codes (PS:...), never titles, ids or URLs."""
import base64, gzip, io, json, re, urllib.parse, urllib.request, zipfile

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HOSTS = ("v3.sg.media-imdb.com", "rest.opensubtitles.org", "dl.opensubtitles.org", "yts-subs.com", "subtitles.yts-subs.com")
MAX_BYTES = 8 * 2**20
MIN_CUES = 50
_AD = re.compile(r"opensubtitles|yts\.|yify|subscene|addic7ed|www\.|https?://|subtitles? (by|downloaded)|synced? (and|&) corrected|advertise"
                 r"|\bsync(ed)? by\b|\bsubs? by\b|\bcaptions? by\b|\bripped by\b",
                 re.I)


def log(c):
    try:
        from common import log as L; L(c)
    except Exception:
        print(c, flush=True)


def _ok_host(url):
    try:
        u = urllib.parse.urlparse(url)
        return u.scheme == "https" and (u.hostname or "").lower() in HOSTS
    except Exception:
        return False


def _get(url, headers=None, timeout=30):
    if not _ok_host(url): raise ValueError("host")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 200: raise ValueError(str(r.status))
        return r.read(MAX_BYTES)


def parse(raw):
    import opensubtitles as OS
    return OS.parse_srt(raw)


def clean_and_check(cues, min_cues=MIN_CUES):
    """drop ad / credit lines; -> cues if this is a real English dialogue subtitle, else []."""
    out = [(a, b, t) for a, b, t in cues if not _AD.search(t) and b > a and b - a < 30]
    if len(out) < min_cues: return []
    txt = " ".join(t for _, _, t in out)
    letters = [c for c in txt if c.isalpha()]
    if not letters or sum(1 for c in letters if c.isascii()) / len(letters) < 0.9: return []
    words = re.findall(r"[a-z']+", txt.lower())
    common = sum(1 for w in words if w in ("the", "you", "i", "to", "a", "and", "it", "is", "what", "me", "that", "of"))
    if not words or common / len(words) < 0.12: return []          # English, not another language in Latin letters
    starts = [a for a, _, _ in out]
    back = sum(1 for x, y in zip(starts, starts[1:]) if y < x - 1.0)
    if back > len(out) * 0.02 or starts[-1] < 300: return []
    return out


def imdb_id(title, year=None, series=False, get=_get):
    q = re.sub(r"[^a-z0-9 ]+", " ", str(title or "").lower()).strip()
    if not q: return None
    try:
        d = json.loads(get("https://v3.sg.media-imdb.com/suggestion/x/" + urllib.parse.quote(q) + ".json"))
    except Exception as e:
        log(f"PS:id:{type(e).__name__}"); return None
    want = {"tvSeries", "tvMiniSeries"} if series else {"movie", "tvMovie", "video"}
    def nrm(s): return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())
    best = None
    for n, x in enumerate(d.get("d") or []):
        if not str(x.get("id", "")).startswith("tt") or x.get("qid") not in want: continue
        sc = (2 if nrm(x.get("l")) == nrm(title) else 0) + (2 if year and x.get("y") == int(year) else 0) - n * 0.01
        if year and x.get("y") and abs(int(x["y"]) - int(year)) > 1: sc -= 3
        if best is None or sc > best[0]: best = (sc, x["id"])
    return best[1] if best and best[0] > 0 else None


def from_os_rest(tt, season=None, episode=None, get=_get):
    num = str(tt)[2:].lstrip("0")
    path = (f"episode-{int(episode)}/imdbid-{num}/season-{int(season or 1)}" if episode is not None else f"imdbid-{num}")
    try:
        items = json.loads(get(f"https://rest.opensubtitles.org/search/{path}/sublanguageid-eng",
                               {"X-User-Agent": "TemporaryUserAgent"}))
    except Exception as e:
        log(f"PS:os:{type(e).__name__}"); return []
    items = [x for x in items if isinstance(x, dict) and str(x.get("SubFormat")).lower() == "srt"
             and str(x.get("SubSumCD", "1")) == "1" and str(x.get("SubDownloadLink", "")).startswith("https://")]
    items.sort(key=lambda x: (str(x.get("SubHearingImpaired")) == "1", -int(x.get("SubDownloadsCnt") or 0)))
    for x in items[:4]:
        try:
            raw = get(x["SubDownloadLink"])
            try: raw = gzip.decompress(raw)
            except OSError: pass
            cues = clean_and_check(parse(raw))
            if cues:
                log("PS:os:ok"); return cues
        except Exception as e:
            log(f"PS:os:dl:{type(e).__name__}")
    return []


def from_yify(tt, get=_get):
    try:
        page = get(f"https://yts-subs.com/movie-imdb/{tt}").decode("utf-8", "replace")
    except Exception as e:
        log(f"PS:yf:{type(e).__name__}"); return []
    links = []
    for m in re.finditer(r'href="(/subtitles/[^"]*english[^"]*)"', page):
        if m.group(1) not in links: links.append(m.group(1))
    for ln in links[:3]:
        try:
            sub = get("https://yts-subs.com" + ln).decode("utf-8", "replace")
            m = re.search(r'data-link="([A-Za-z0-9+/=]+)"', sub)
            if not m: continue
            raw = get(base64.b64decode(m.group(1)).decode())
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                name = next((n for n in z.namelist() if n.lower().endswith(".srt")), None)
                if not name: continue
                cues = clean_and_check(parse(z.read(name)))
            if cues:
                log("PS:yf:ok"); return cues
        except Exception as e:
            log(f"PS:yf:dl:{type(e).__name__}")
    return []


def fetch_public(plan, k=None, get=_get):
    """-> [(start, end, text)] real English subtitle cues, or []."""
    try:
        import opensubtitles as OS
        title, year, season, episode = OS.meta(plan, k)
        if not title: return []
        series = episode is not None
        tt = imdb_id(title, year, series, get)
        if not tt:
            log("PS:noid"); return []
        cues = from_os_rest(tt, season, episode, get)
        if not cues and not series:
            cues = from_yify(tt, get)
        log("PS:ok" if cues else "PS:miss")
        return cues
    except Exception as e:
        log(f"PS:x:{type(e).__name__}"); return []
