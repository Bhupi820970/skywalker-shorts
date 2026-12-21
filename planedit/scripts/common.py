"""Shared helpers. Public repo: logs are coded only, details go to an encrypted report."""
import os, json, base64, time, random, asyncio, subprocess, re, unicodedata
from nacl.secret import SecretBox
from nacl import public, encoding

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPORT = {"t0": time.time(), "events": []}

def log(code):
    print(code, flush=True)

def note(**kw):
    REPORT["events"].append(kw)

def _box():
    return SecretBox(base64.b64decode(os.environ["DATA_KEY"]))

def enc_bytes(b):
    return base64.b64encode(_box().encrypt(b))

def dec_bytes(b64):
    return _box().decrypt(base64.b64decode(b64))

def load_enc(rel, default):
    p = os.path.join(ROOT, rel)
    if not os.path.exists(p):
        return default
    return json.loads(dec_bytes(open(p, "rb").read()))

def save_enc(rel, obj):
    p = os.path.join(ROOT, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(enc_bytes(json.dumps(obj, ensure_ascii=False, indent=1).encode()))

def write_report(path="report.enc"):
    REPORT["seconds"] = int(time.time() - REPORT["t0"])
    pk = public.PublicKey(open(os.path.join(ROOT, "report_pubkey.txt")).read().strip().encode(), encoding.Base64Encoder())
    open(path, "wb").write(base64.b64encode(public.SealedBox(pk).encrypt(json.dumps(REPORT, ensure_ascii=False, default=str).encode())))

def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()

def run(cmd, timeout=None):
    """subprocess with arg list (no shell). stderr kept for the encrypted report only."""
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        note(cmd=cmd[0], rc=r.returncode, err=r.stderr[-1500:])
        raise RuntimeError(f"{cmd[0]} failed")
    return r.stdout

async def nap(lo=30, hi=90):
    await asyncio.sleep(random.uniform(lo, hi))

async def flood(fn, tries=3):
    from telethon.errors import FloodWaitError
    for _ in range(tries):
        try:
            return await fn()
        except FloodWaitError as e:
            log(f"W:{e.seconds}")
            await asyncio.sleep(e.seconds + 3)
    raise RuntimeError("flood")

async def tg_client():
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    import logging
    logging.disable(logging.CRITICAL)
    c = TelegramClient(StringSession(os.environ["TG_SESSION"]), int(os.environ["TG_API_ID"]), os.environ["TG_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized():
        log("E:auth")
        raise RuntimeError("tg not authorized")
    return c

def is_language_free(plan):
    """BiBi Dec 18: edits that need NO particular audio language (Firefly-style music edits): mode music_only, an explicit
    language_free flag, or a plan with no dialogue lines at all. Accepts raw v2 plans (timeline) and normalized plans (scenes)."""
    if not isinstance(plan, dict):
        return False
    if (plan.get("mode") or "") == "music_only" or plan.get("language_free") is True:
        return True
    if isinstance(plan.get("timeline"), list):      # raw v2 plan
        return not any(isinstance(b, dict) and b.get("type") == "dialogue_clip" and str(b.get("dialogue_start") or "").strip()
                       for b in plan["timeline"])
    if isinstance(plan.get("scenes"), list):        # normalized plan
        return not any(isinstance(s_, dict) and str(s_.get("dialogue_start_text") or "").strip() for s_ in plan["scenes"])
    return False

any_lang = is_language_free


# ---------------- BiBi Dec 21: anime = Japanese audio + English soft subtitles (ESUB) allowed ----------------
# Anime plans STILL prefer an English-audio file. When none exists, a file with a Japanese audio track AND an English
# soft (container) text subtitle track is accepted: the Japanese track is used, the English subtitle gives the words.
# Hindi-only audio is never accepted (even with ESUB). Live-action plans are unchanged: English audio required.
# Burned-in (hardcoded) subtitles stay rejected by hardsub.py; only soft subtitle STREAMS count here.
ANIME_KINDS = ("anime",)
_EN_CODES = ("eng", "en", "english")
_JA_CODES = ("jpn", "ja", "japanese", "jap")
_TEXT_SUBS = ("subrip", "ass", "ssa", "mov_text", "webvtt", "text")
_SIGNS_ONLY = re.compile(r"\b(signs?|songs?|forced|commentary|lyrics?)\b", re.I)


def is_anime(plan):
    """anime plan: kind / content_type / category == anime, or an explicit allow_jpn_esub flag from the plan / queue."""
    if not isinstance(plan, dict):
        return False
    if plan.get("allow_jpn_esub") is True:
        return True
    return any(str(plan.get(f) or "").strip().lower() in ANIME_KINDS for f in ("kind", "content_type", "category"))


def _stream_lang(s):
    t = {str(k).lower(): str(v) for k, v in ((s or {}).get("tags") or {}).items()}
    return t.get("language", "").strip().lower(), t.get("title", "").strip().lower()


def audio_is_english(s):
    lang, title = _stream_lang(s)
    return lang in _EN_CODES or bool(re.search(r"\beng(?:lish)?\b", title))


def audio_is_japanese(s):
    lang, title = _stream_lang(s)
    return lang in _JA_CODES or bool(re.search(r"\b(japanese|jpn|jap)\b", title))


def english_soft_sub_streams(streams):
    """English TEXT subtitle streams inside the container (soft subs), full-dialogue tracks first (signs/songs last)."""
    out = []
    for s in streams or []:
        if (s or {}).get("codec_type") != "subtitle" or str(s.get("codec_name") or "").lower() not in _TEXT_SUBS:
            continue
        lang, title = _stream_lang(s)
        if not (lang in _EN_CODES or (lang in ("", "und") and re.search(r"\beng(?:lish)?\b", title))):
            continue
        disp = s.get("disposition") or {}
        signs = bool(_SIGNS_ONLY.search(title)) or bool(disp.get("forced"))
        out.append((1 if signs else 0, int(s.get("index") or 0), s))
    return [s for _sg, _i, s in sorted(out, key=lambda x: (x[0], x[1]))]


def jpn_esub_tracks(streams):
    """(japanese_audio_stream_index, english_soft_sub_stream_index) when the file has NO English audio but a Japanese
    audio track plus an English soft subtitle track (full dialogue, not signs-only). Else None. Hindi is never picked."""
    auds = [s for s in streams or [] if (s or {}).get("codec_type") == "audio"]
    if not auds or any(audio_is_english(s) for s in auds):
        return None
    ja = [s for s in auds if audio_is_japanese(s)]
    subs = [s for s in english_soft_sub_streams(streams) if not _SIGNS_ONLY.search(_stream_lang(s)[1])
            and not (s.get("disposition") or {}).get("forced")]
    if not ja or not subs:
        return None
    ja.sort(key=lambda s: (bool(re.search(r"commentary", _stream_lang(s)[1])), int(s.get("index") or 0)))
    return int(ja[0].get("index") or 0), int(subs[0].get("index") or 0)


def source_lang_mode(streams, plan):
    """'eng' (English audio inside), 'jpn_esub' (anime plan: Japanese audio + English soft subtitles) or 'no'."""
    auds = [s for s in streams or [] if (s or {}).get("codec_type") == "audio"]
    if any(audio_is_english(s) for s in auds):
        return "eng"
    if is_anime(plan) and jpn_esub_tracks(streams):
        return "jpn_esub"
    return "no"

ALIAS = {"Raw_Media_Vault": "Skywalker_Vault", "Final_4K_Outputs": "Skywalker Final 4K"}   # Skywalker's own channels only

async def channels(c, names=("Raw_Media_Vault", "Final_4K_Outputs")):
    real = {ALIAS.get(n, n).lower(): n for n in names}
    out = {}
    async for d in c.iter_dialogs():
        nm = (d.name or "").strip().lower()
        if d.is_channel and nm in real and real[nm] not in out:
            out[real[nm]] = d.entity
    for n in names:                                   # a missing own channel is created (never merged/moved/deleted)
        if n not in out:
            from telethon import functions
            r = await c(functions.channels.CreateChannelRequest(title=ALIAS.get(n, n), about="Skywalker private", broadcast=True))
            out[n] = r.chats[0]; log(f"CH:new:{n}")
    return out

async def _old_channels(c, names=()):
    out = {}
    async for d in c.iter_dialogs():
        if d.is_channel and d.name in names and d.name not in out:
            out[d.name] = d.entity
    return out

def gh_dispatch(event_type, payload):
    import urllib.request
    repo = os.environ["GITHUB_REPOSITORY"]
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/dispatches", method="POST",
        data=json.dumps({"event_type": event_type, "client_payload": payload}).encode(),
        headers={"Authorization": "Bearer " + (os.environ.get("GH_PAT") or os.environ["GH_TOKEN"]), "Accept": "application/vnd.github+json", "User-Agent": "tgef"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status
