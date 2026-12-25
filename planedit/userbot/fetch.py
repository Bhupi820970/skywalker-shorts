"""Get the plan's media into Raw_Media_Vault (vault first, else AUTO FILTER BOT), then dispatch render."""
import os, sys, re, json, time, random, asyncio, datetime, hashlib
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from common import log, note, load_enc, save_enc, enc_bytes, write_report, norm, nap, flood, tg_client, channels, gh_dispatch
from telethon import types, functions
from telethon.errors import ChatForwardsRestrictedError
from telethon.helpers import add_surrogate, del_surrogate

PRIMARY_BOT = os.environ.get("PRIMARY_FILTER_BOT", "")  # primary bot username (secret)
BOT = os.environ.get("FILTER_BOT", "")                  # old bot username (secret, not used when PRIMARY is set)
# BiBi Dec 18: 2nd + 3rd fallback bots, comma list in a secret (never in the repo / logs).
# An entry is a username, or "name:<chat title words>" resolved from the account's own dialogs at run time.
FALLBACK_BOTS = os.environ.get("FALLBACK_FILTER_BOTS", "")

from common import is_language_free, is_anime, jpn_esub_tracks
import hardsub as HS   # BiBi Dec 21: burned-in / hardcoded subtitle files are never used

import source_qc as SQ   # BiBi Dec 24: look at the frames when a file is searched

async def _picture_ok(c, m, state, name=""):
    """Look at sampled frames. False = burned-in subs, cam print, logo, or unreadable picture."""
    mid = getattr(m, "id", None)
    clean = set(state.get("vault_pic_ok") or [])
    dirty = set(state.get("vault_pic_bad") or [])
    if mid in dirty:
        return False
    if mid in clean:
        return True
    if SQ.filename_bad_print(name) or SQ.filename_site_logo(name) or HS.filename_has_hardsub(name):
        if mid is not None:
            dirty.add(mid); state["vault_pic_bad"] = sorted(dirty)[-800:]
        log("PIC:name")
        return False
    import tgstream
    sv = None
    try:
        size = int(getattr(m.file, "size", 0) or 0)
        if size <= 0:
            log("PIC:unread"); return False
        sv, port = await tgstream._serve(c, m, size)
        ext = os.path.splitext(getattr(m.file, "name", None) or "x.mkv")[1] or ".mkv"
        url = f"http://127.0.0.1:{port}/pic{ext}"
        ok, why = await asyncio.to_thread(SQ.check_source, url, name)
    except Exception as e:
        log(f"PIC:x:{type(e).__name__}"); ok, why = False, "unread"
    finally:
        if sv is not None:
            try: sv.close()
            except Exception: pass
    log(f"PIC:{why}")
    if mid is not None and why != "unread":
        if ok:
            clean.add(mid); state["vault_pic_ok"] = sorted(clean)[-800:]
        else:
            dirty.add(mid); state["vault_pic_bad"] = sorted(dirty)[-800:]
    return bool(ok)


def any_lang(plan):
    """BiBi Dec 18: music_only / language_free / dialogue-free edits accept any audio language (Firefly-style);
    dialogue edits need English audio. Shared definition in scripts/common.py."""
    return is_language_free(plan)
MIN_MOVIE, MIN_EP = 300 * 1024 ** 2, 50 * 1024 ** 2
MAX_PREF, MAX = 3 * 1024 ** 3, 8 * 1024 ** 3
QRE = re.compile(r"(1080p|2160p|4k|uhd)", re.I)
BAD = re.compile(r"\b(cam|hdcam|camrip|hdts|ts|telesync|sample|trailer|trailers|teaser|promo|preview|recap|featurette|screener|scr|dvdrip|360p|480p|540p|560p|576p|720p)\b", re.I)
DM_MAX, JOIN_MAX = 200, 12   # BiBi Dec 24: daily filter-bot requests 200
NOREPLY_MAX = 2   # consecutive B:noreply from one bot -> skip that bot for the rest of the run
_DEAD_BOTS = set()

def _skip_bots():
    raw = os.environ.get("SKIP_BOTS", "").strip()
    return {x.strip() for x in raw.split(",") if x.strip()} if raw else set()

def _record_dead_bot(bname):
    _DEAD_BOTS.add(bname)
    try:
        cur = set(json.load(open("dead_bots.json"))) if os.path.exists("dead_bots.json") else set()
        cur.add(bname)
        json.dump(sorted(cur), open("dead_bots.json", "w"))
    except Exception:
        pass

def ep_tag(plan, ep):
    return f"S{int(plan.get('season') or 1):02d}E{int(ep):02d}"

def vinfo(m):
    d = m.document
    if not d: return None
    name = next((a.file_name for a in d.attributes if isinstance(a, types.DocumentAttributeFilename)), "") or ""
    if not ((d.mime_type or "").startswith("video") or name.lower().endswith((".mkv", ".mp4", ".avi", ".mov", ".webm"))): return None
    va = next((a for a in d.attributes if isinstance(a, types.DocumentAttributeVideo)), None)
    return {"name": name, "size": d.size, "caption": (m.message or "")[:200], "w": getattr(va, "w", 0) or 0, "h": getattr(va, "h", 0) or 0,
            "dur": getattr(va, "duration", 0) or 0}

def _is_1080_ok(vi):
    if not vi: return False
    if BAD.search((vi.get("name") or "") + " " + (vi.get("caption") or "")): return False
    w, h = vi.get("w") or 0, vi.get("h") or 0
    if (w or h) and not (h >= 1000 or w >= 1800): return False
    return True

def _is_hd_ok(vi):
    if not vi: return False
    if BAD.search((vi.get("name") or "") + " " + (vi.get("caption") or "")): return False
    w, h = vi.get("w") or 0, vi.get("h") or 0
    if (w or h) and not (h >= 700 or w >= 1200): return False
    return True

NOISE = re.compile(r"\b(movie|film|full|hd|uhd|4k|1080p|2160p|720p|hindi|dubbed|dual audio|english|subbed|download|watch|official|chapter|part|the|a|an|of|and)\b", re.I)
NOISE_Q = re.compile(r"\b(movie|film|full|hd|uhd|4k|1080p|2160p|720p|hindi dubbed|hindi|dubbed|dual audio|download|watch online|official)\b", re.I)
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
EP_IN_TITLE_RE = re.compile(r"\bs0?\d+\s*(?:e|ep|episode)\s*0?\d+\b", re.I)

def clean_title(t):
    t = re.sub(r"[\(\[\{<].*?[\)\]\}>]", " ", t or "")
    t = NOISE_Q.sub(" ", t)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", " ", t)).strip()

def _with_tag(base, tag):
    if not tag: return base
    if EP_IN_TITLE_RE.search(base): return base
    return f"{base} {tag}".strip()

def query_variants(plan, ep):
    """Clean title first (never duplicating SxxExx), then sensible fallbacks. Max 5 tries."""
    yr = f" {plan['year']}" if plan.get("year") and plan["content_type"] == "movie" else ""
    tag = ep_tag(plan, ep) if ep is not None else ""
    ct = clean_title(plan["title"])
    base_ct = re.sub(r"\s+", " ", EP_IN_TITLE_RE.sub(" ", ct)).strip() or ct
    core = re.sub(r"\s+", " ", NOISE.sub(" ", base_ct)).strip()
    w = base_ct.split()
    cand = []
    if ep is not None:
        s_num = int(plan.get("season") or 1); e_num = int(ep)
        cand.append(f"{base_ct} {tag} 1080p")      # bot searches filenames: ask for 1080p directly
        # plan's own search_query (may carry an alternate / romaji title) is tried within the 3-DM cap;
        # skipped when it is just the title again (then the old order stays exactly as before)
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            csq = re.sub(r"\b(?:season|s)\s*0?\d+\b|\b(?:episode|ep|e)\s*0?\d+\b", " ", csq, flags=re.I)
            csq = re.sub(r"\s+", " ", csq).strip()
            if csq and norm(csq) != norm(base_ct) and not norm(csq).startswith(norm(base_ct)):
                cand.append(_with_tag(csq, tag))
        cand.append(f"{base_ct} {tag}")
        cand.append(f"{base_ct} S{s_num}E{e_num:02d}")
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            if csq: cand.append(_with_tag(csq, tag))
        cand.append(f"{base_ct} Season {s_num} Episode {e_num}")
        if core and norm(core) != norm(base_ct):
            cand.append(f"{core} {tag}")
    else:
        cand.append(base_ct + yr + " 1080p")       # bot searches filenames: ask for 1080p directly
        # movie alternate title from the plan must be inside the 3-DM cap (it used to sit after the slice)
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            if csq and norm(csq) != norm(base_ct):
                cand.append(csq + " 1080p")
        cand.append(base_ct + " 1080p")
        cand.append(base_ct + yr)
        cand.append(base_ct)
        if core and norm(core) != norm(base_ct):
            cand.append(core + yr)
            cand.append(core)
        for sq in (plan.get("search_queries") or []):
            csq = clean_title(sq)
            if csq: cand.append(csq)
        if len(w) > 3:
            cand.append(" ".join(w[:3]) + yr)
        cand.append(plan["title"] + yr)
    out, seen = [], set()
    for q in cand:
        k = norm(q)
        if k and k not in seen: seen.add(k); out.append(q.strip())
    return out[:3]   # max 3 DMs per title (anti-spam)

def ep_matches(plan, n, ep, loose=False):
    s_num = int(plan.get("season") or 1); e_num = int(ep)
    if re.search(rf"\bs0?{s_num}\s*(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    if re.search(rf"\bseason\s*0?{s_num}\b.*\b(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    if ep_tag(plan, ep).lower() in n.replace(" ", ""): return True
    # Release names such as "[SubsPlease] Ore dake Level Up na Ken - 12" write the episode after a dash.
    # Normalization removes the dash, leaving "... ken 12 1080p".
    # Do not use this when the file name names a different season.
    other_season = re.search(r"\bs0?(\d+)\s*(?:e|ep|episode)\s*0?\d+\b", n) or re.search(r"\bseason\s*0?(\d+)\b", n)
    if other_season and int(other_season.group(1)) != s_num: return False
    if re.search(rf"\b0?{e_num}\s+(?:\d{{3,4}}p|4k|uhd)\b", n) or re.search(rf"\b0?{e_num}$", n): return True
    if loose and re.search(rf"\b(?:e|ep|episode)\s*0?{e_num}\b", n): return True
    return False

# Alternate names used in file names. A file named with one of these is the same title.
TITLE_ALIASES = {
    "jujutsu kaisen": ["jjk"],
    "solo leveling": ["ore dake level up na ken"],
    "demon slayer": ["kimetsu no yaiba"],
    "attack on titan": ["shingeki no kyojin"],
}

def _alias_hit(plan, n):
    title = norm(plan.get("title") or "")
    for key, alts in TITLE_ALIASES.items():
        if key in title and any(re.search(rf"\b{re.escape(a)}\b", n) for a in alts):
            return True
    for sq in (plan.get("search_queries") or []):
        q = norm(re.sub(r"\b(?:s\d+\s*e\d+|season\s*\d+|episode\s*\d+|\d{3,4}p|english|dub)\b", " ", str(sq), flags=re.I))
        if q and len(q) >= 3 and re.search(rf"\b{re.escape(q)}\b", n):
            return True
    return False

def matches(plan, name, ep, loose=False):
    n = norm(name)
    base_title = re.sub(r"\s+", " ", EP_IN_TITLE_RE.sub(" ", clean_title(plan["title"]))).strip() or plan["title"]
    toks = norm(base_title).split()
    if loose:    # drop filler words (chapter/part/the/movie...) so "John Wick 3 Parabellum" still matches "...Chapter 3..."
        toks = [t for t in norm(NOISE.sub(" ", base_title)).split()] or toks
    if not all(t in n.split() or t in n for t in toks) and not _alias_hit(plan, n): return False
    if plan.get("year") and plan["content_type"] == "movie":
        y = int(plan["year"])
        yrs = [int(x) for x in YEAR_RE.findall(n)]
        if loose:
            if yrs and not any(abs(x - y) <= 1 for x in yrs): return False
        else:
            if str(y) not in n: return False
    if ep is not None and not ep_matches(plan, n, ep, loose=loose): return False
    return True

def rank(line, year=None):
    has_q = 1 if QRE.search(line) else 0
    res = 2160 if re.search(r"2160p|4k|uhd", line, re.I) else (1080 if re.search(r"1080p", line, re.I) else 0)
    codec = 0 if re.search(r"\bav1\b", line, re.I) else 1
    m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB)", line, re.I)
    sz = int(float(m.group(1)) * (1024 ** 3 if m.group(2).upper() == "GB" else 1024 ** 2)) if m else 0
    yr_hit = 1 if (year and str(year) in line) else 0
    pref_sz = 1 if (not sz or sz <= MAX_PREF) else 0
    eng_hit = 1 if ENG_TAG.search(line) else 0
    return (has_q, eng_hit, yr_hit, res, codec, pref_sz, sz), sz

# BiBi Dec 18: dialogue edits require English audio (no Japanese-only / Hindi-only audio).
# Multi-audio releases (e.g. English + Hindi + Japanese) must be kept because they include English.
HINDI_ONLY = re.compile(r"\b(hindi|hin|tamil|tam|telugu|tel|malayalam|kannada|punjabi|bengali|bhojpuri|urdu|japanese|jap|jpn)\b", re.I)
ENG_TAG = re.compile(r"\b(?:eng(?:lish)?(?![\s._-]*sub(?:s|titles?)?\b)|dual|multi(?:[\s\-]*audio)?|multiaudio)\b", re.I)

def _is_hindi_only(text):
    t = text or ""
    return bool(HINDI_ONLY.search(t)) and not bool(ENG_TAG.search(t))

# BiBi Dec 21: anime may use Japanese audio + English soft subtitles (ESUB) when no English-audio file exists.
JPN_TAG = re.compile(r"\b(japanese|jap|jpn)\b", re.I)
ESUB_TAG = re.compile(r"\b(?:e[\s\-]?subs?|msubs?|eng(?:lish)?[\s\-]*sub(?:s|titles?|bed)?|subbed)\b", re.I)

def _label_lang_skip(lbl, plan):
    """label-only language skip. Anime plans: a Japanese-labelled file is NOT skipped (its real tracks decide: Japanese
    audio + English soft subtitles is accepted). A Hindi-only label is still skipped for every plan."""
    t = (lbl or "").replace(".", " ").replace("_", " ")
    if not _is_hindi_only(t): return False
    if is_anime(plan) and JPN_TAG.search(t): return False
    return True

NAV_BTN = re.compile(r"^(?:next|back|prev|previous|pages?\b|send\s*all|language|quality|season|episode|year|close|cancel|help|home|backup|join|updates|how\s*to)", re.I)
PREV_BTN = re.compile(r"(?:\bprev(?:ious)?\b|\bback\b|«|⬅|◀|⏮)", re.I)
NEXT_BTN = re.compile(r"(?:\bnext\b|»|›|➡️|➡|▶|⏭|\bpage\s*[2-9]\b|\b1\s*/\s*[2-9]\d*\b)", re.I)

def _pick_hash(line):
    return hashlib.sha1((line or "").encode("utf-8", "ignore")).hexdigest()[:12]

def _skip_vault_ids():
    raw = os.environ.get("SKIP_VAULT_IDS", "").strip()
    out = set()
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit():
            out.add(int(part))
    return out

def _skip_pick_hashes():
    raw = os.environ.get("SKIP_PICK_HASHES", "").strip()
    return {p.strip() for p in raw.split(",") if p.strip()}

def find_next_button(buttons):
    """Locate a 'Next' pagination button in inline keyboard rows; ignores Prev/Back/«."""
    for ri, row in enumerate(buttons or []):
        for ci, bt in enumerate(row or []):
            txt = (getattr(bt, "text", "") or "").strip()
            if not txt or PREV_BTN.search(txt):
                continue
            if NEXT_BTN.search(txt):
                # Avoid plain non-clickable page indicator like "1/5" unless it has a forward cue or callback data
                if re.fullmatch(r"\d+\s*/\s*\d+", txt) and not getattr(bt, "data", None):
                    continue
                return (ri, ci)
    return None

def _result_links(m):
    """Extract (line, action) pairs from start= TextUrl/URL buttons OR Kakashi-style inline callback file buttons."""
    out = []
    sg = add_surrogate(m.message or "")
    for e in (m.entities or []):
        if isinstance(e, types.MessageEntityTextUrl) and "start=" in (e.url or ""):
            ls = sg.rfind("\n", 0, e.offset) + 1
            le = sg.find("\n", e.offset)
            le = len(sg) if le < 0 else le
            out.append((del_surrogate(sg[ls:le]), ("url", e.url)))
    for ri, row in enumerate(m.buttons or []):
        for ci, bt in enumerate(row):
            txt = (getattr(bt, "text", "") or "").strip()
            u = getattr(bt, "url", None) or ""
            if "start=" in u:
                out.append((txt, ("url", u)))
            elif txt and not NAV_BTN.match(re.sub(r"^[^\w]+", "", txt)):
                # BiBi Dec 18: Solo Leveling S01E12 results were listed as file buttons but skipped.
                # Accept a file button whether it is a callback button or a URL button.
                if re.search(r"\d+(?:\.\d+)?\s*(?:GB|MB)|\b(?:mkv|mp4|1080p|2160p|4k|720p)\b", txt, re.I):
                    if getattr(bt, "data", None):
                        out.append((txt, ("cb", (ri, ci))))
                    elif u:
                        out.append((txt, ("urlbtn", (ri, ci, u))))
                    else:
                        # File label is visible on the button; click it by its position.
                        out.append((txt, ("cb", (ri, ci))))
    return out

def _is_searching(m):
    t = norm(m.message or "")
    return t.startswith("searching") or "searching for" in t

def _is_not_found(m):
    t = norm(m.message or "")
    return any(p in t for p in ("not found", "no results", "couldn t find", "could not find", "not available", "check spelling", "no files", "sorry"))

# BiBi Dec 21: the own vault is ALWAYS searched first and its files reused; the movie bot is asked only when no usable
# vault file exists. The render accepts 720p (>= 700 px), so a 720p name tag no longer hides a vault file.
BAD_VAULT = re.compile(BAD.pattern.replace("|720p", ""), re.I)

def loose_key(plan, ep):
    """title-level vault reference: cleaned title (dots/underscores/brackets/quality words gone) + year (+ episode)."""
    core = norm(NOISE.sub(" ", clean_title(plan.get("title") or ""))) or norm(plan.get("title") or "")
    return "L|" + core + "|" + str(plan.get("year") or "") + "|" + (ep_tag(plan, ep) if ep is not None else "")

def vault_candidate_ok(i, ep, al, title="", plan=None):
    """pure: is this vault file usable as a source at all (length, size, resolution, not a trailer/cam, language tag)?
    The plan's own title words are removed first, so a title word that looks like a tag never hides the file."""
    if not i: return False
    w_, h_ = i.get("w") or 0, i.get("h") or 0
    if (w_ or h_) and not (h_ >= 700 or w_ >= 1200): return False
    lbl = (i.get("name") or "") + " " + (i.get("caption") or "")
    lbl_s = lbl.replace(".", " ").replace("_", " ")
    own = set(norm(title).split())
    if BAD_VAULT.search(" ".join(w for w in norm(lbl_s).split() if w not in own)): return False
    if HS.filename_has_hardsub(lbl): return False
    if (i.get("size") or 0) < (MIN_EP if ep is not None else MIN_MOVIE): return False
    if i.get("dur") and i["dur"] < (1200 if ep is not None else 3600): return False
    # "Org Hindi" releases carry the original audio too, so do not skip them just because Hindi is in the name.
    org_dual = bool(re.search(r"\b(org|original)\b", lbl_s, re.I)) and not bool(re.search(r"\b(japanese|jap|jpn)\b", lbl_s, re.I))
    # BiBi Dec 21: anime plans keep Japanese-labelled files (Japanese audio + English soft subtitles is allowed)
    if not al and (_label_lang_skip(lbl_s, plan) if plan is not None else _is_hindi_only(lbl_s)) and not org_dual: return False
    return True

async def _vault_lang_ok(c, m, state, al, anime=False):
    """dialogue edits: English audio inside (checked once per file, remembered). 'unk' (untagged) is allowed.
    Anime: a Japanese audio + English soft subtitle file returns "jpn" (truthy; used only when no English file exists)."""
    if al: return True
    eng = set(state.get("vault_eng_ids") or [])
    if m.id in eng: return True
    jes = set(state.get("vault_jpnesub_ids") or [])
    if anime and m.id in jes: return "jpn"
    lc = await (_lang_check(c, m, allow_jpn_esub=True) if anime else _lang_check(c, m))
    if lc == "jpn_esub":
        jes.add(m.id); state["vault_jpnesub_ids"] = sorted(jes)[-500:]; log("V:jpnesub"); return "jpn"
    if lc == "no":
        noeng = set(state.get("vault_noeng") or []); noeng.add(m.id)
        state["vault_noeng"] = sorted(noeng)[-500:]; log("V:noeng"); return False
    if lc == "eng":
        eng.add(m.id); state["vault_eng_ids"] = sorted(eng)[-500:]
    return True

async def from_vault(c, vault, plan, ep, state):
    key = norm(plan["title"]) + "|" + str(plan.get("year") or "") + "|" + (ep_tag(plan, ep) if ep is not None else "")
    lk = loose_key(plan, ep)
    if state.get("vault_ver") != 3:      # v3: index rebuilt after trailers/short clips were wrongly picked (Dec 16)
        state["vault_index"] = {}
        state["vault_ver"] = 3
    idx = state.setdefault("vault_index", {})
    al = any_lang(plan)
    anime = is_anime(plan)
    # Only files proven to have no English audio and no English subtitles (vault_noeng), files the render already
    # rejected as low resolution, and the per-job failed files being retried (noeng/dlg/lowres) are skipped.
    bad = set() if (al or anime) else set(state.get("vault_noeng") or [])   # anime: Japanese-only files are re-checked for ESUB
    if anime: bad |= set(state.get("vault_noesub") or [])   # render proved: no English audio and no Japanese + ESUB
    bad |= set(state.get("vault_lowres") or [])
    bad |= _skip_vault_ids()
    bad |= set(state.get("vault_hsub") or [])       # files render found burned-in subtitles in
    bad |= set(state.get("vault_pic_bad") or [])    # frames showed hardsubs, cam print, or a logo
    bad |= set(state.get("vault_timeout") or [])    # files that timed out during streaming/render
    second = None   # anime: newest Japanese audio + English soft subtitle file (fallback)
    # 1) the saved vault reference of this movie (an earlier plan of the same title): no scan, no bot
    for kk in (key, lk):
        mid = idx.get(kk)
        if not mid or int(mid) in bad: continue
        try: m = await c.get_messages(vault, ids=int(mid))
        except Exception: m = None
        if m and vault_candidate_ok(vinfo(m), ep, al, plan.get("title") or "", plan):
            ok_ = await _vault_lang_ok(c, m, state, al, anime)
            if ok_ == "jpn":
                second = second or m.id; continue      # anime: English audio still preferred, look for it first
            if ok_:
                nm = ((getattr(getattr(m, "file", None), "name", "") or "") + " " + (m.message or ""))
                if not await _picture_ok(c, m, state, nm):
                    log("V:picbad"); continue
                idx[key] = idx[lk] = m.id; log("V:ref"); return m.id, key
    # 2) scan the whole vault, newest first (the file he just added wins); "English" is never required in the name
    async for m in c.iter_messages(vault, limit=None):
        i = vinfo(m)
        if not i or m.id in bad or not vault_candidate_ok(i, ep, al, plan.get("title") or "", plan): continue
        if not matches(plan, i["name"] + " " + i["caption"], ep, loose=True): continue
        ok_ = await _vault_lang_ok(c, m, state, al, anime)
        if not ok_: continue
        if ok_ == "jpn":
            second = second or m.id; continue
        nm = ((i.get("name") or "") + " " + (i.get("caption") or ""))
        if not await _picture_ok(c, m, state, nm):
            log("V:picbad"); continue
        idx[key] = idx[lk] = m.id; return m.id, key
    if second is not None:
        try: sm = await c.get_messages(vault, ids=int(second))
        except Exception: sm = None
        if sm is not None:
            nm = ((getattr(getattr(sm, "file", None), "name", "") or "") + " " + (sm.message or ""))
            if await _picture_ok(c, sm, state, nm):
                idx[key] = idx[lk] = second; log("V:jpnesub:use"); return second, key
            log("V:picbad")
    return None, key

async def ask_bot(c, bot, q, plan, ep, state, loose):
    """One DM to the filter bot; waits for actual start= result links (ignores 'Searching...' placeholders)."""
    state.pop("_last_noreply", None)
    last = await c.get_messages(bot, limit=1); base = last[0].id if last else 0
    await asyncio.sleep(random.uniform(10, 15))   # BiBi Dec 24: gap between bot requests
    await flood(lambda: c.send_message(bot, q)); state["dms"] += 1; log("B:dm")
    reply = None; end = time.time() + 90
    searching_at = None; not_found_at = None; other_at = None
    while time.time() < end and reply is None:
        await asyncio.sleep(4)
        async for m in c.iter_messages(bot, min_id=base, limit=15):
            if m.out: continue
            if _result_links(m) or vinfo(m):     # button/link list OR a bot that sends the file straight away
                reply = m; break
            if _is_not_found(m):
                not_found_at = not_found_at or time.time()
            elif _is_searching(m):
                searching_at = searching_at or time.time()
            else:
                other_at = other_at or time.time()
        if reply is None:
            now = time.time()
            if not_found_at and now - not_found_at > 8: break
            if searching_at and now - searching_at > 40: break
            if other_at and not searching_at and now - other_at > 20: break
    if reply is None:
        if not not_found_at:
            state["_last_noreply"] = True
        log("B:notfound" if not_found_at else "B:noreply")
        return None
    skip_hashes = _skip_pick_hashes()
    pool, cands, fallback, links, rej = _parse_candidates(reply, plan, ep, loose, skip_hashes=skip_hashes)
    pages_checked = 1
    # Paginate up to 3 pages total (page 1 + up to 2 Next clicks) when page 1 has no valid 1080p English candidate
    cur_reply = reply
    while not pool and pages_checked < 3 and getattr(cur_reply, "buttons", None):
        nxt = find_next_button(cur_reply.buttons)
        if not nxt:
            break
        ri, ci = nxt
        prev_txt = cur_reply.message or ""
        prev_links = [x[0] for x in links]
        last_p = await c.get_messages(bot, limit=1)
        base_p = max(cur_reply.id, last_p[0].id if last_p else 0)
        await asyncio.sleep(random.uniform(10, 15))
        try:
            await flood(lambda: cur_reply.click(ri, ci))
            pages_checked += 1
            log(f"B:page{pages_checked}")
        except Exception:
            log("B:pagex")
            break
        # Wait briefly for either the message to edit in place or a new result message to arrive
        new_reply = None
        wait_end = time.time() + 14
        while time.time() < wait_end and new_reply is None:
            await asyncio.sleep(2)
            try:
                edited = await c.get_messages(bot, ids=cur_reply.id)
                if edited:
                    e_links = _result_links(edited)
                    if (edited.message or "") != prev_txt or [x[0] for x in e_links] != prev_links:
                        new_reply = edited
                        break
            except Exception:
                pass
            async for m in c.iter_messages(bot, min_id=base_p, limit=5):
                if not m.out and (_result_links(m) or vinfo(m)):
                    new_reply = m
                    break
        if new_reply is None:
            break
        cur_reply = new_reply
        pool, cands, fallback, links, rej = _parse_candidates(cur_reply, plan, ep, loose, skip_hashes=skip_hashes)
    note(stage="fetch", bot_lines=len(cands), fallback_lines=len(fallback), loose=loose, links=len(links), pages=pages_checked, rej=rej[:25])
    if not pool:
        log("B:c0")
        if links:
            # The bot already answered with a file list. Asking it again only repeats the same list.
            state["_listed"] = True
        return None
    return pool[:6]

def _parse_candidates(reply, plan, ep, loose, skip_hashes=None):
    min_sz = MIN_EP if ep is not None else MIN_MOVIE
    cands, fallback, rej = [], [], []
    skip_hashes = skip_hashes or set()
    links = _result_links(reply)
    if not links and vinfo(reply):             # direct-file bot: the reply itself is the candidate
        vi0 = vinfo(reply); links = [((vi0["name"] or "") + " " + (vi0["caption"] or ""), ("direct", reply))]
    al = any_lang(plan)
    late = []
    for line, action in links:
        if _pick_hash(line) in skip_hashes:
            rej.append(("skip", "")); continue
        qt = (re.search(r"2160p|4k|uhd|1080p|720p|480p", line, re.I) or [""])[0].lower()
        if BAD.search(line): rej.append(("bad", qt, BAD.search(line).group(0).lower())); continue
        if HS.filename_has_hardsub(line): rej.append(("hsub", qt)); log("HSUB:reject"); continue
        # "Org Hindi" releases carry the original audio too, so keep them when the bot lists them.
        org_dual = bool(re.search(r"\b(org|original)\b", line, re.I)) and not bool(re.search(r"\b(japanese|jap|jpn)\b", line, re.I))
        if not al and _label_lang_skip(line, plan) and not org_dual: rej.append(("hin", qt)); continue
        jpn_late = (not al) and _is_hindi_only(line) and not org_dual   # anime: Japanese-labelled line, tried after the others
        if not matches(plan, line, ep, loose): rej.append(("nomatch", qt)); continue
        k, sz = rank(line, plan.get("year"))
        if sz and not (min_sz <= sz <= MAX): rej.append(("size", qt, round(sz / 1024 ** 3, 1))); continue
        if jpn_late: late.append((k, line, action, reply))
        elif QRE.search(line): cands.append((k, line, action, reply))
        else: fallback.append((k, line, action, reply))   # bot truncates filenames at ~55 chars so '1080p' can be cut off
    cands.sort(key=lambda x: x[0], reverse=True)
    fallback.sort(key=lambda x: x[0], reverse=True)
    late.sort(key=lambda x: x[0], reverse=True)
    return cands + fallback + late, cands, fallback, links, rej


LANG_NON_EN = re.compile(r"\b(hin|hindi|tam|tamil|tel|telugu|mal|kan|ben|urd|mar|guj|pan|jpn|ja|japanese|kor|ko|spa|es|fre|fra|fr|ger|deu|de|ita|it|rus|ru|chi|zho|zh|por|pt|ara|tha|ind|vie|tur|pol)\b", re.I)
LANG_EN = re.compile(r"\b(eng|en|english)\b", re.I)

async def _lang_check(c, msg, allow_jpn_esub=False):
    """Userbot-side language check right when the bot sends a file: reads only the first few MB
    (MKV/MP4 headers hold the track list), never the whole file.
    'eng' = English audio inside (including Multi Audio with English); 'no' = non-English audio only (e.g. Japanese/Hindi); 'unk' = untagged."""
    import subprocess, json as _j
    tmp = "lang_head.bin"
    try:
        with open(tmp, "wb") as fh:
            n = 0
            async for ch in c.iter_download(msg.media, request_size=512 * 1024):
                fh.write(ch); n += len(ch)
                if n >= 8 * 1024 * 1024: break
        out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", tmp], capture_output=True, text=True, timeout=60).stdout
        ss = _j.loads(out or "{}").get("streams") or []
    except Exception:
        ss = []
    finally:
        try: os.remove(tmp)
        except OSError: pass
    nm = ((getattr(getattr(msg, "file", None), "name", "") or "") + " " + (msg.message or ""))
    return classify_lang(ss, nm, allow_jpn_esub)

def classify_lang(ss, nm="", allow_jpn_esub=False):
    """pure: ffprobe streams (+ file name / caption) -> 'eng' | 'jpn_esub' | 'no' | 'unk'.
    'jpn_esub' only for anime plans (allow_jpn_esub): no English audio, but a Japanese audio track AND an English soft
    (container text) subtitle track. Hindi-only audio is 'no' even with English subtitles."""
    def tag(s): return ((s.get("tags") or {}).get("language", "") + " " + (s.get("tags") or {}).get("title", "")).lower()
    auds = [tag(s) for s in ss if s.get("codec_type") == "audio"]
    # BiBi Dec 18: dialogue edits require English audio. Multi-audio files (e.g. Hindi + Japanese + English) pass here
    # because one audio stream is English. English audio always wins, also for anime.
    if any(LANG_EN.search(t) for t in auds): return "eng"
    # BiBi Dec 21: anime may use the Japanese track when English soft subtitles are inside the file.
    if allow_jpn_esub and jpn_esub_tracks(ss): return "jpn_esub"
    if auds and all(LANG_NON_EN.search(t) for t in auds): return "no"
    if any(LANG_NON_EN.search(t) for t in auds) and not any(not t.strip() for t in auds): return "no"
    nm = (nm or "").replace(".", " ").replace("_", " ")
    if HINDI_ONLY.search(nm) and not ENG_TAG.search(nm):
        # track list unreadable (header too short / index at the end): an anime file labelled Japanese + ESUB is let
        # through; the render reads the real tracks again and fails 'noeng' (next file) when they are not there.
        if allow_jpn_esub and not auds and JPN_TAG.search(nm) and ESUB_TAG.search(nm): return "unk"
        return "no"                              # Hindi/Japanese/other-language-only release: blocked for good
    return "unk"

async def from_bot(c, vault, plan, ep, state):
    used_today = int(state.get("dms") or 0) if state.get("day") == datetime.date.today().isoformat() else 0
    if os.environ.get("VAULT_ONLY") == "1" or (state.get("cap_day") == datetime.date.today().isoformat() and used_today >= DM_MAX):
        state["_hit_cap"] = True; log("B:cap:vaultonly"); return None
    # Strictly use Kakashi (PRIMARY_BOT) when configured; never fall back to old Hindi bot
    src_bots = PRIMARY_BOT if PRIMARY_BOT.strip() else BOT
    bots = []
    for b in (src_bots + "," + FALLBACK_BOTS).split(","):     # 1st primary, then 2nd, then 3rd
        b = b.strip()
        if b and b not in bots: bots.append(b)
    # cooldown ledger: a title the bot could not give us is NOT asked again for 3 days (stops repeat requests)
    akey = norm(plan["title"]) + "|" + str(plan.get("year") or "") + "|" + (ep_tag(plan, ep) if ep is not None else "")
    asked = state.setdefault("asked", {}); today = datetime.date.today()
    last = asked.get(akey)
    is_retry = bool(_skip_vault_ids() or _skip_pick_hashes())
    if last and (today - datetime.date.fromisoformat(last)).days < 3 and not os.environ.get("ONLY_TITLE") and not os.environ.get("PLAN_RUN") and not is_retry:   # manual + plan + retry runs skip cooldown
        log("B:cool"); return None
    for bi, bname in enumerate(bots):
        if bi: log(f"B:next{bi + 1}")
        res = await _from_one_bot(c, vault, plan, ep, state, bname)
        if res: asked.pop(akey, None); return res
        if state.get("_hit_cap"): return None
    asked[akey] = today.isoformat()
    if len(asked) > 2000: state["asked"] = dict(sorted(asked.items(), key=lambda kv: kv[1])[-2000:])
    return None

async def _resolve_bot(c, bname, state):
    if not bname.lower().startswith("name:"):
        return await c.get_entity(bname.lstrip("@"))
    want = norm(bname[5:]).split()
    cache = state.setdefault("bot_ids", {})
    if cache.get(bname):
        try: return await c.get_entity(cache[bname])
        except Exception: cache.pop(bname, None)
    async for d in c.iter_dialogs(limit=400):
        e = d.entity
        if not getattr(e, "bot", False): continue
        hay = norm((d.name or "") + " " + (getattr(e, "username", "") or "")).replace(" ", "")
        if want and all(w in hay for w in want):
            cache[bname] = e.id; return e
    return None

def _parse_start_url(u):
    u = u or ""
    m_pay = re.search(r"start=([\w-]+)", u)
    if not m_pay:
        return None, None
    m_bot = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]{4,})\?", u, re.I)
    if not m_bot:
        m_bot = re.search(r"domain=([A-Za-z0-9_]{4,})", u, re.I)
    return (m_bot.group(1) if m_bot else None), m_pay.group(1)

_NOFILE_TXT = re.compile(r"not found|expired|invalid|verify|shortlink|join|subscribe|try again|limit|quota|sorry|channel", re.I)

async def _send_start_target(c, bot, u, state):
    t_uname, pay = _parse_start_url(u)
    if not pay:
        return None, 0
    target = bot
    same = True
    cur_u = (getattr(bot, "username", None) or "").lower()
    if t_uname and t_uname.lower() != cur_u:
        try:
            ent = await _resolve_bot(c, t_uname, state)
            if ent is not None:
                target = ent
                same = False
        except Exception:
            pass
    last_t = await c.get_messages(target, limit=1)
    base_t = last_t[0].id if last_t else 0
    await flood(lambda: c.send_message(target, "/start " + pay))
    log("B:st" if same else "B:st2")
    return target, base_t

async def _from_one_bot(c, vault, plan, ep, state, bname):
    if bname in _DEAD_BOTS or bname in _skip_bots():
        log("B:skipdead"); return None
    if state["dms"] >= DM_MAX:
        state["_hit_cap"] = True; log("B:cap"); return None
    try:
        bot = await _resolve_bot(c, bname, state)
    except Exception:
        bot = None
    if bot is None:
        log("B:nobot"); return None
    cands = None
    nr_streak = 0
    msg = None
    for i, q in enumerate(query_variants(plan, ep)):
        if state["dms"] >= DM_MAX:
            state["_hit_cap"] = True; log("B:cap"); break
        if i: log(f"B:retry{i}"); await asyncio.sleep(random.uniform(10, 15))     # BiBi Dec 24: 10-15s gap between searches
        note(stage="fetch", query=q)                                               # encrypted report only
        state.pop("_listed", None)
        cands = await ask_bot(c, bot, q, plan, ep, state, loose=i > 0)
        if cands:
            nr_streak = 0
            # look at the files from this search; if none is clean, search again (up to 3 searches)
        else:
            if state.pop("_last_noreply", False):
                nr_streak += 1
                if nr_streak >= NOREPLY_MAX:
                    _record_dead_bot(bname); log("B:dead")
                    break
            else:
                nr_streak = 0
            state.pop("_listed", None)
            continue
        msg = None; best_hd = None
        jpn_fb = None   # anime: Japanese audio + English soft subtitles file, used only when no English-audio file comes
        cbx_streak = 0
        for ci_, (_, line, action, reply_msg) in enumerate(cands[:5]):   # try up to 5 files per bot before falling back to next bot
            note(stage="fetch", pick=line)
            last2 = await c.get_messages(bot, limit=1); base2 = max(reply_msg.id, last2[0].id if last2 else 0)
            target = bot
            await asyncio.sleep(random.uniform(10, 15))
            kind, val = action
            got = None
            if kind == "direct":
                got = val
            elif kind == "url":
                target, b_t = await _send_start_target(c, bot, val, state)
                if target is None: continue
                base2 = b_t if target is not bot else max(base2, b_t)
            elif kind == "urlbtn":
                ri, ci, u = val
                if "start=" in (u or ""):
                    target, b_t = await _send_start_target(c, bot, u, state)
                    if target is None: continue
                    base2 = b_t if target is not bot else max(base2, b_t)
                else:
                    try:
                        res = await flood(lambda: reply_msg.click(ri, ci)); log("B:cb"); cbx_streak = 0
                        ru = getattr(res, "url", None) or ""
                        if "start=" in ru:
                            await asyncio.sleep(random.uniform(10, 15))
                            target, b_t = await _send_start_target(c, bot, ru, state)
                            if target is None: continue
                            base2 = b_t if target is not bot else max(base2, b_t)
                    except Exception:
                        log("B:cbx"); cbx_streak += 1
                        if cbx_streak >= 2: break
                        continue
            else:
                ri, ci = val
                try:
                    res = await flood(lambda: reply_msg.click(ri, ci)); log("B:cb"); cbx_streak = 0
                    ru = getattr(res, "url", None) or ""
                    if "start=" in ru:
                        await asyncio.sleep(random.uniform(10, 15))
                        target, b_t = await _send_start_target(c, bot, ru, state)
                        if target is None: continue
                        base2 = b_t if target is not bot else max(base2, b_t)
                except Exception:
                    log("B:cbx"); cbx_streak += 1
                    if cbx_streak >= 2: break
                    continue
            end = time.time() + (0 if got is not None else 240)   # BiBi Dec 24: wait up to 4 min for the bot to deliver the file
            txt_at = None
            hopped = False
            while time.time() < end and got is None:
                await asyncio.sleep(5)
                async for m in c.iter_messages(target, min_id=base2, limit=10):
                    if m.out: continue
                    if vinfo(m): got = m; break
                    if not hopped:
                        rlinks = _result_links(m)
                        hop_u = next((a[1] for _l, a in rlinks if a[0] == "url" and "start=" in (a[1] or "")), None)
                        if hop_u:
                            hopped = True
                            await asyncio.sleep(random.uniform(10, 15))
                            t2, b2 = await _send_start_target(c, target, hop_u, state)
                            if t2 is not None:
                                target, base2 = t2, b2
                                txt_at = None
                                break
                    if _NOFILE_TXT.search(m.message or ""):
                        txt_at = txt_at or time.time()
                # Do not stop early on a text reply. Bots often send "join channel" style text
                # and deliver the file 30-80s later. The 4 min wait stays until a file arrives.
            if got is None: log("B:nofile:txt" if txt_at else "B:nofile"); continue
            vi = vinfo(got)
            if HS.filename_has_hardsub((vi.get("name") or "") + " " + (vi.get("caption") or "")):
                log("HSUB:reject"); continue          # burned-in subtitles: never stored in the vault, try the next file
            nm = (vi.get("name") or "") + " " + (vi.get("caption") or "")
            if not await _picture_ok(c, got, state, nm):
                log("PIC:reject"); continue           # frames show hardsubs, a cam print, or a logo: try the next file
            if _is_1080_ok(vi):
                if any_lang(plan):                   # music_only: any audio language is fine
                    msg = got; break
                lc = await (_lang_check(c, got, allow_jpn_esub=True) if is_anime(plan) else _lang_check(c, got)); log(f"B:lang:{lc}")
                if lc == "no":                       # no English audio (e.g. Japanese/Hindi only): try the next file, never store it
                    note(stage="fetch", rejected_noeng=vi.get("name")); continue
                if lc == "jpn_esub":
                    # BiBi Dec 21: English audio is still preferred for anime. Keep this file and try the remaining
                    # candidates whose label does not name Hindi/Japanese first; none left -> use this file.
                    if jpn_fb is None: jpn_fb = (got, line)
                    if any(not _is_hindi_only(l2) for _k2, l2, _a2, _r2 in cands[ci_ + 1:5]):
                        log("B:jpnesub:fb"); continue
                    got, line = jpn_fb
                state["_last_lang"] = lc
                try: json.dump({"pick_hash": _pick_hash(line)}, open("last_pick.json", "w"))
                except OSError: pass
                msg = got; break
            log("B:lowres"); note(stage="fetch", rejected_lowres={"w": vi.get("w"), "h": vi.get("h")})
        if msg is None and jpn_fb is not None:
            msg, line = jpn_fb; state["_last_lang"] = "jpn_esub"; log("B:jpnesub")
            try: json.dump({"pick_hash": _pick_hash(line)}, open("last_pick.json", "w"))
            except OSError: pass
        if msg is None:
            log("B:noclean")
            continue
        break
    if msg is None:
        return None
    await nap()
    try:
        r = await flood(lambda: c.forward_messages(vault, msg)); log("F:ok")
        return (r[0] if isinstance(r, list) else r).id
    except ChatForwardsRestrictedError:
        log("F:x"); path = await msg.download_media(file="dl_tmp.bin"); log("D:ok"); await nap()
        r = await flood(lambda: c.send_file(vault, path, supports_streaming=True, caption=""))
        os.remove(path); log("U:ok"); return r.id

async def main():
    plan = json.load(open("plan.json"))
    state = load_enc("data/state.enc", {})
    today = datetime.date.today().isoformat()
    if state.get("day") != today: state.update(day=today, dms=0, joins=0)
    state.pop("_hit_cap", None)
    c = await tg_client(); ch = await channels(c); vault = ch["Raw_Media_Vault"]
    def _src_plan(base_plan, src):
        q = str(src.get("search_query") or "").strip()
        if not q:
            return base_plan
        m_yr = re.search(r"\b((?:19|20)\d{2})\b", q)
        yr = int(m_yr.group(1)) if m_yr else base_plan.get("year")
        tit = re.sub(r"\s*\(?\b(?:19|20)\d{2}\b\)?\s*$", "", q).strip() or base_plan.get("title")
        sp = dict(base_plan)
        sp["title"] = tit
        sp["year"] = yr
        sp["search_queries"] = [q]
        return sp

    movie_srcs = [s_ for s_ in (plan.get("sources") or []) if isinstance(s_, dict) and s_.get("id")]
    if plan["content_type"] == "movie" and len(movie_srcs) > 1:
        items = [(str(s_["id"]), None, _src_plan(plan, s_)) for s_ in movie_srcs]
    else:
        eps = plan.get("episodes") or [None] if plan["content_type"] != "movie" else [None]
        items = [(str(ep) if ep is not None else "main", ep, plan) for ep in eps]
    ids = {}
    for slot_id, ep, sub_plan in items:
        mid, key = await from_vault(c, vault, sub_plan, ep, state)
        if mid: log("V:hit")
        else:
            log("V:miss"); mid = await from_bot(c, vault, sub_plan, ep, state)
            if mid:
                state["vault_index"][key] = mid
                state["vault_index"][loose_key(sub_plan, ep)] = mid      # next plan of this movie reuses it (no bot)
                lk = "vault_anylang_ids" if any_lang(sub_plan) else ("vault_jpnesub_ids" if state.pop("_last_lang", None) == "jpn_esub" else "vault_eng_ids")   # music_only files are not language-checked
                ids_ = set(state.get(lk) or [])
                ids_.add(mid)
                state[lk] = sorted(ids_)[-500:]
        if not mid:
            hit_cap = bool(state.pop("_hit_cap", False))
            save_enc("data/state.enc", state)
            log("E:cap" if hit_cap else "E:nomedia")
            await c.disconnect(); return 1
        ids[slot_id] = mid
    state.pop("_hit_cap", None)
    save_enc("data/state.enc", state)
    await c.disconnect()
    if is_anime(plan): plan["allow_jpn_esub"] = True     # render: Japanese audio + English soft subtitles allowed
    blob = enc_bytes(json.dumps({"plan": plan, "vault_ids": ids, "artifact": os.environ.get("WANT_ARTIFACT") == "1"}).encode()).decode()
    if os.environ.get("INLINE_RENDER") == "1":      # queue runner renders next, in the same job (no dispatch)
        open("render_blob.txt", "w").write(blob); log("R:inline")
    else:
        st = gh_dispatch("media_ready", {"blob": blob}); log(f"R:{st}")
    return 0

if __name__ == "__main__":
    try:
        rc = asyncio.run(main())
    except Exception as e:
        note(stage="fetch", error=f"{type(e).__name__}: {str(e)[:300]}"); log("E:fetch"); rc = 1
    write_report("report_fetch.enc"); sys.exit(rc)
