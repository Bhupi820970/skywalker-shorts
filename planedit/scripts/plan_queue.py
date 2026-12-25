"""Plan queue. Public repo: logs are coded only (no titles/ids/names).
  check : cheap, no Telegram. Lists Drive 'EditPlans', decides if a worker run is needed (writes work=0/1 to GITHUB_OUTPUT).
  run   : worker. Processes ALL unprocessed plans one by one, oldest first (fetch -> render inline), marks each done/failed.
Tracking = data/state.enc (encrypted): plans[drive_file_id] = {mt: modifiedTime, status, attempts, reason}.
Plans are data only: parsed + schema-validated, never executed."""
import time
import os, sys, json, time, fnmatch, datetime, subprocess, urllib.request, hashlib, re, io, asyncio
sys.path.insert(0, os.path.dirname(__file__))

MAX_ATTEMPTS = 3
JOB_BUDGET = 240 * 60          # s: stop cleanly after 4 h so large 15-20 file batches hand off safely to next cron
AUTH_BACKOFF = 3600            # s: after a Telegram auth failure cron stops retrying for 1 h (manual run ignores it)
DEFAULT_FLOOR = "2026-12-10T18:30:00Z"
FINAL = ("done", "dup", "invalid", "skipped")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def log(c): print(c, flush=True)

# ---------------- pure logic (unit-testable) ----------------
SKIP_NAMES = ("readme", "catalog", "music", "songs", "example", "template", "prompt", "notes", "instructions")
def wanted(name, mime):
    n = (name or "").strip().lower()
    if not n or n.startswith("."): return False
    if any(n.startswith(x) for x in SKIP_NAMES): return False
    return n.endswith(".json") or mime in ("application/vnd.google-apps.document", "text/plain", "application/json")

# BiBi Dec 21: the same title is not made again within 7 days (scheduled runs; a manual run may allow it).
# State keeps only a hash of the normalised title, never the title itself.
TITLE_COOLDOWN_DAYS = 7

def title_key(title):
    from preflight import title_hash
    return title_hash(title)[:24]

def cooldown_on():
    return os.environ.get("ALLOW_SAME_TITLE", "0").strip().lower() not in ("1", "true", "yes")

def _day_epoch(d):
    try: return datetime.datetime.strptime(str(d)[:10], "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc).timestamp()
    except Exception: return None

def title_cooldown_until(state, history, title, now=None):
    """-> epoch when this title may be made again, or None (free now). Uses state title_done + rendered history."""
    now = time.time() if now is None else now; win = TITLE_COOLDOWN_DAYS * 86400
    k = title_key(title); last = []
    ts = (state.get("title_done") or {}).get(k)
    if ts: last.append(float(ts))
    for it in (history or {}).get("items") or []:
        if isinstance(it, dict) and it.get("title") and title_key(it["title"]) == k:
            d = _day_epoch(it.get("date"))
            if d: last.append(d)
    recent = [x for x in last if now - x < win]
    return (max(recent) + win) if recent else None

def record_title_done(state, title, now=None):
    now = time.time() if now is None else now
    td = state.setdefault("title_done", {})
    td[title_key(title)] = int(now)
    for k in [k for k, v in td.items() if now - float(v) > 30 * 86400]: td.pop(k, None)
    return state

def migrate(state, files):
    """First run on the new schema: old 'processed' id list -> done; older leftovers (never picked by the old newest-first
    logic) are baselined as skipped so they are not rendered by surprise."""
    if "plans" in state: return state
    old = set(state.get("processed", []))
    cts = [f["ct"] for f in files if f["id"] in old]
    floor = max(cts) if cts else DEFAULT_FLOOR
    plans = {}
    for f in files:
        if f["id"] in old: plans[f["id"]] = {"mt": f["mt"], "status": "done", "attempts": 1}
        elif f["ct"] <= floor: plans[f["id"]] = {"mt": f["mt"], "status": "skipped", "attempts": 0, "reason": "baseline"}
    state["plans"] = plans
    return state

def unprocessed(state, files, retry_failed=False):
    """Files still to do, oldest first. Same id + same modifiedTime that is final/failed(max attempts) is skipped."""
    plans = state.get("plans", {})
    out = []
    for f in files:
        e = plans.get(f["id"])
        if e is None: out.append(f); continue
        if os.environ.get("ONLY_NAME") and os.environ["ONLY_NAME"].lower() in f.get("name", "").lower():
            out.append(f); continue                          # explicitly named plan -> (re)make it even if done before
        same = e.get("mt") is None or e.get("mt") == f["mt"]
        if not same: out.append(f); continue                 # edited / re-uploaded -> new version
        if retry_failed and e.get("status") == "invalid": out.append(f); continue   # cheap local re-check (was often a network hiccup)
        if e.get("status") in FINAL: continue
        if e.get("reason") == "cooldown" and cooldown_on() and float(e.get("cool_until") or 0) > time.time():
            continue                                         # same title made < 7 days ago: waits, file untouched on Drive
        if e.get("status") == "failed":
            if retry_failed and e.get("reason") in ("fetch", "cap", "render"):
                out.append(f)
            continue
        if e.get("attempts", 0) >= MAX_ATTEMPTS: continue    # retry/running but out of attempts
        out.append(f)
    out.sort(key=lambda f: (f["mt"], f["ct"]))
    return out

def attempts_for(state, f, retry_failed=False):
    e = state.get("plans", {}).get(f["id"])
    if e is None or (e.get("mt") not in (None, f["mt"])): return 0
    if retry_failed and (e.get("status") == "invalid" or (e.get("status") == "failed" and e.get("reason") in ("fetch", "cap", "render"))): return 0
    return e.get("attempts", 0)

# ---------------- content fingerprint + failed-plan log ----------------
HASH_STATUSES = ("done", "dup", "failed", "invalid")

def sha_of(raw):
    if raw is None: return None
    b = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    return hashlib.sha256(b).hexdigest()

def content_dup(state, f, sha):
    """Another Drive id with the same file name AND the same bytes that already ended as done/dup/failed/invalid."""
    if not sha: return False
    for oid, e in state.get("plans", {}).items():
        if oid == f["id"]: continue
        if e.get("sha256") == sha and e.get("name") == f.get("name") and e.get("status") in HASH_STATUSES:
            return True
    return False

FP_ENV = ("FAILED_PLANS_CHAT_ID", "TG_SESSION", "TG_API_ID", "TG_API_HASH")
FP_SESSION_ENV = ("TG_SESSION", "TG_API_ID", "TG_API_HASH")
# When FAILED_PLANS_CHAT_ID is not set, the failed-plans forum is found by its dialog title in the logged-in account.
FP_TITLES = ("failed plans",)
FP_TOPIC_WORD = "skywalker"      # topic of this repo inside the shared failed-plans forum, matched by title
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

def fp_configured():
    """Telegram session present. FAILED_PLANS_CHAT_ID is optional: without it the forum is found by title."""
    return all(os.environ.get(k, "").strip() for k in FP_SESSION_ENV)

def fp_chat_id():
    raw = os.environ.get("FAILED_PLANS_CHAT_ID", "").strip()
    if not raw: return None
    try: return int(raw)
    except ValueError: return None

def _safe_name(name):
    n = re.sub(r'[\\/\r\n"]+', "_", str(name or "plan")).strip() or "plan"
    return n[:150]

def failed_caption(name, status, reason, attempts):
    why = WHY_MSG.get(reason or "", "")
    r = f"{reason} ({why})" if (reason and why) else (reason or why or "-")
    ts = datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    return f"Failed plan: {name}\nstatus: {status}\nreason: {r}\nattempts: {attempts}\ntime: {ts}"[:1024]

def fp_topic_id():
    try:
        t = int(os.environ.get("FAILED_PLANS_TOPIC_TGEF", "").strip() or 0)
    except ValueError:
        return None
    return t if t > 0 else None

async def _fp_entity(c, chat_id):
    """Resolve the target chat; a fresh session may not know a private supergroup until dialogs are loaded."""
    try:
        return await c.get_entity(chat_id)
    except Exception:
        pass
    dialogs = await c.get_dialogs()
    try:
        return await c.get_entity(chat_id)
    except Exception:
        pass
    from telethon import utils
    for d in dialogs or []:
        ent = getattr(d, "entity", d)
        try:
            if utils.get_peer_id(ent) == chat_id: return ent
        except Exception:
            continue
    raise ValueError("failed-plans chat not found")

def _fp_norm_title(t):
    return re.sub(r"\s+", " ", str(t or "")).strip().lower()

async def _fp_find_by_title(c):
    """Find the existing failed-plans forum by dialog title (case/space-insensitive). Prefers the forum (topics)
    version over an old basic group with the same title. Never creates or renames anything. -> entity or None."""
    best = None
    async for d in c.iter_dialogs():
        if _fp_norm_title(getattr(d, "name", "")) not in FP_TITLES:
            continue
        ent = getattr(d, "entity", d)
        if getattr(ent, "forum", False):
            return ent
        if best is None and getattr(d, "is_group", False):
            best = ent
    return best

async def _fp_topics(c, ent):
    from telethon import functions
    try:
        res = await c(functions.messages.GetForumTopicsRequest(peer=ent, offset_date=0, offset_id=0, offset_topic=0, limit=100))
    except Exception:
        res = await c(functions.channels.GetForumTopicsRequest(channel=ent, offset_date=0, offset_id=0, offset_topic=0, limit=100))
    return [(getattr(t, "id", None), getattr(t, "title", "") or "") for t in getattr(res, "topics", []) or [] if getattr(t, "id", None)]

async def _fp_topic_for_repo(c, ent):
    """Topic named for this repo (title contains the repo word) -> its id; else None (= the forum's General topic)."""
    if not getattr(ent, "forum", False):
        return None
    try:
        tops = await _fp_topics(c, ent)
    except Exception:
        return None
    for tid, title in tops:
        if FP_TOPIC_WORD in _fp_norm_title(title):
            return tid
    return None

async def _fp_send(chat_id, topic_id, fname, data, caption):
    from common import tg_client                       # same Telethon session setup as the rest of this repo
    c = None
    try:
        c = await tg_client()
        if chat_id is None:
            ent = await _fp_find_by_title(c)
            if ent is None:
                log("FP:noforum"); return False
            if topic_id is None:
                topic_id = await _fp_topic_for_repo(c, ent)
        else:
            ent = await _fp_entity(c, chat_id)
        bio = io.BytesIO(data); bio.name = fname
        await c.send_file(ent, bio, caption=caption, reply_to=topic_id, force_document=True)
        return True
    finally:
        if c is not None:
            try: await c.disconnect()
            except Exception: pass

def upload_failed_plan(name, raw_bytes, status, reason, attempts):
    """Post the failed plan file to the failed-plans forum topic with this repo's own Telegram session.
    Missing config -> False (nothing sent, no crash). Logs coded tags only."""
    if not fp_configured():
        log("FP:off"); return False
    try:
        chat_id = fp_chat_id()          # None -> locate the forum by its title
        topic_id = fp_topic_id()
        data = raw_bytes.encode("utf-8") if isinstance(raw_bytes, str) else (bytes(raw_bytes) if raw_bytes else b"")
        fname = _safe_name(name or "plan.json")
        if not data:
            base = fname.rsplit(".", 1)[0] if "." in fname else fname
            fname = base + "_failed.txt"
            data = failed_caption(name, status, reason, attempts).encode("utf-8")
        ok = bool(asyncio.run(asyncio.wait_for(
            _fp_send(chat_id, topic_id, fname, data, failed_caption(name, status, reason, attempts)), 180)))
        log("FP:ok" if ok else "FP:x"); return ok
    except Exception:
        log("FP:x"); return False

def mark_final_failure(fid, name, raw, status, reason, attempts=None):
    """Record a final failure (+fingerprint) and try the one-time upload; fp_sent only when Telegram accepted it."""
    kw = {"status": status, "reason": reason, "name": name}
    sha = sha_of(raw)
    if sha: kw["sha256"] = sha
    if attempts is not None: kw["attempts"] = attempts
    prev = failed_entry(fid)
    if prev.get("fp_sent"):
        kw.update(fp_pending=False)                  # already posted once (manual retry failed again) -> never post twice
    else:
        kw.update(fp_pending=True, fp_v=int(prev.get("fp_v", 0)) + 1)
    mark(fid, **kw)
    try_failed_upload(fid, raw)

def failed_entry(fid):
    from common import load_enc
    return dict(load_enc("data/state.enc", {}).get("plans", {}).get(fid, {}))

def try_failed_upload(fid, raw=None, d=None, f=None):
    from common import load_enc
    e = load_enc("data/state.enc", {}).get("plans", {}).get(fid, {})
    if e.get("fp_sent") or not e.get("fp_pending"): return
    if not fp_configured(): log("FP:off"); return
    if raw is None and d is not None and f is not None:
        try: raw = read_text(d, f)
        except Exception: raw = None
    if upload_failed_plan(e.get("name") or (f or {}).get("name") or "plan.json", raw,
                          e.get("status"), e.get("reason"), e.get("attempts", 0)):
        cur = failed_entry(fid)
        if cur.get("fp_v") == e.get("fp_v"):
            mark(fid, fp_sent=True, fp_pending=False)
        else:
            log("FP:stale")                          # a newer failure was recorded meanwhile -> post that one next run

def sweep_failed_uploads(d, files):
    """Flip 'running' entries that used all attempts to failed; retry ONLY the upload for final failures not yet posted."""
    from common import load_enc
    plans = load_enc("data/state.enc", {}).get("plans", {})
    byid = {f["id"]: f for f in (files or [])}
    for fid, e in list(plans.items()):
        if e.get("status") == "running" and e.get("attempts", 0) >= MAX_ATTEMPTS:
            kw = {"status": "failed", "reason": e.get("reason") or "interrupted"}
            if fid in byid: kw.setdefault("name", byid[fid]["name"])
            if not e.get("fp_sent"): kw["fp_pending"] = True
            mark(fid, **kw); log("Q:stuck->failed")
    plans = load_enc("data/state.enc", {}).get("plans", {})
    todo = [fid for fid, e in plans.items() if e.get("fp_pending") and not e.get("fp_sent")]
    if not todo: return
    if not fp_configured(): log("FP:off"); return
    for fid in todo:
        try_failed_upload(fid, None, d, byid.get(fid))
    push_state()

def pending_failed_uploads(state):
    plans = state.get("plans", {})
    if any(e.get("fp_pending") and not e.get("fp_sent") for e in plans.values()): return True
    return any(e.get("status") == "running" and e.get("attempts", 0) >= MAX_ATTEMPTS for e in plans.values())

# ---------------- Drive ----------------
PLANS_FOLDER = "1asRucwDJkolxRsDtSevEZZZi5Zq3c_8V"     # Drive EditPlans/skywalker_plans (Skywalker only)

def _get(url, t=40):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=t).read().decode("utf-8", "ignore")

def _list_drive_api():
    """Paginated Drive API v3 listing when API key or service account credentials are present."""
    api_key = os.environ.get("GOOGLE_DRIVE_API_KEY", "").strip()
    sa_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not api_key and not sa_json:
        return None
    try:
        from googleapiclient.discovery import build as gbuild
        if sa_json:
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_info(
                json.loads(sa_json), scopes=["https://www.googleapis.com/auth/drive.readonly"]
            )
            svc = gbuild("drive", "v3", credentials=creds, cache_discovery=False)
        else:
            svc = gbuild("drive", "v3", developerKey=api_key, cache_discovery=False)
        files, tok = [], None
        while True:
            resp = svc.files().list(
                q=f"'{PLANS_FOLDER}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, modifiedTime, createdTime)",
                pageSize=200, pageToken=tok, orderBy="createdTime asc"
            ).execute()
            for it in resp.get("files") or []:
                name, mime = it.get("name") or "", it.get("mimeType") or ""
                if wanted(name, mime):
                    mt = it.get("modifiedTime") or "x"
                    files.append({"id": it["id"], "name": name, "mime": mime, "mt": mt, "ct": it.get("createdTime") or mt})
            tok = resp.get("nextPageToken")
            if not tok:
                break
        return files
    except Exception:
        log("Q:driveapi:fb")
        return None

def list_drive():
    """Drive listing: paginated Drive API when credentials exist, else public folderview fallback."""
    api_files = _list_drive_api()
    if api_files is not None:
        return "api", api_files
    import html as H
    try: page = _get(f"https://drive.google.com/embeddedfolderview?id={PLANS_FOLDER}")
    except Exception: log("Q:nodrive"); return None, None
    files = []
    for m in re.finditer(r'href="https://(docs|drive)\.google\.com/(document|file)/d/([\w-]+)[^"]*".*?flip-entry-title">([^<]+)<(.*?)flip-entry-last-modified"><div>([^<]*)<', page, re.S):
        kind, did, name, mt = m.group(2), m.group(3), H.unescape(m.group(4)).strip(), m.group(6).strip()
        mime = "application/vnd.google-apps.document" if kind == "document" else "application/json"
        if wanted(name, mime): files.append({"id": did, "name": name, "mime": mime, "mt": mt or "x", "ct": mt or "x"})
    return "public", files

def read_text(d, f):
    if f["mime"] == "application/vnd.google-apps.document":
        return _get(f"https://docs.google.com/document/d/{f['id']}/export?format=txt")
    return _get(f"https://drive.google.com/uc?export=download&id={f['id']}")

QUEUED_STALE_SEC = 2 * 3600    # a run still 'queued' after 2 h never got a runner (zombie) -> does not count as busy

def _run_age_sec(x, now=None):
    try:
        t = datetime.datetime.fromisoformat(str(x.get("created_at", "")).replace("Z", "+00:00"))
        return (now if now is not None else time.time()) - t.timestamp()
    except Exception:
        return 0.0                                     # unknown age -> treat as recent (busy)

def run_counts_busy(x, me, status, now=None):
    if str(x.get("id")) == str(me): return False
    if status == "queued" and _run_age_sec(x, now) > QUEUED_STALE_SEC: return False
    return True

# Skywalker workflows that use Skywalker's Telegram session (pages/box clip commits never count as busy)
TG_WORKFLOWS = ("plan-edit", "tpl-demo", "tg-source", "tg-songs-add", "tg-songs-setup")

def other_active_runs():
    repo, tok, me = os.environ["GITHUB_REPOSITORY"], os.environ.get("GH_TOKEN", ""), str(os.environ.get("GITHUB_RUN_ID", ""))
    n = 0
    for st in ("in_progress", "queued", "waiting"):
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/runs?status={st}&per_page=50",
                                     headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json", "User-Agent": "tgef"})
        with urllib.request.urlopen(req, timeout=20) as r:
            n += sum(1 for x in json.load(r).get("workflow_runs", []) if x.get("name") in TG_WORKFLOWS and run_counts_busy(x, me, st))
    return n

def set_output(v):
    p = os.environ.get("GITHUB_OUTPUT")
    if p: open(p, "a").write(f"work={v}\n")
    log(f"Q:work={v}")

def set_more_work(v):
    val = 1 if v else 0
    p = os.environ.get("GITHUB_OUTPUT")
    if p: open(p, "a").write(f"more_work={val}\n")
    log(f"Q:more={val}")

def should_continue(state, files, tried, *, budget_hit=False, halted=False,
                    retry_failed=False, only_name="", max_items=0, has_blob=False):
    """True when another plan-edit run should be dispatched after this run releases Telegram."""
    if has_blob or halted or only_name or int(max_items or 0) > 0:
        return False
    rem = unprocessed(state, files or [], retry_failed=retry_failed)
    if not rem:
        return False
    untried = [f for f in rem if (f["id"], f["mt"]) not in tried]
    if untried:
        return True
    plans = state.get("plans", {})
    return any((plans.get(f["id"]) or {}).get("reason") != "cap" for f in rem)

def check():
    from common import load_enc
    manual = os.environ.get("EVENT_NAME") == "workflow_dispatch"
    if os.environ.get("PLAN_BLOB", "").strip(): return set_output(1)
    state = load_enc("data/state.enc", {})
    retry_failed = os.environ.get("RETRY_FAILED") == "1"
    today = datetime.date.today().isoformat()
    if not manual:
        if time.time() - state.get("auth_fail", 0) < AUTH_BACKOFF: log("Q:halt"); return set_output(0)
        # The daily bot-search cap only limits asking the bots. Files already in the vault need no bot search,
        # so a capped day never skips the run: the worker tries the vault first for every plan.
        if state.get("cap_day") == today: log("Q:capday:vaultonly")
        try:
            if other_active_runs(): log("Q:busy"); return set_output(0)
        except Exception: log("Q:busy?")        # can't tell -> the shared concurrency group still keeps it serial
    d, files = list_drive()
    if files is None: return set_output(0)
    state = migrate(state, files)
    todo = unprocessed(state, files, retry_failed=retry_failed)
    pend = pending_failed_uploads(state)
    if pend: log("Q:fp_pending")
    log(f"Q:todo={len(todo)}")
    set_output(1 if (todo or pend) else 0)

# ---------------- run ----------------
def git(*a):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True)

def push_state():
    """Commit only planedit/data (encrypted state). Never rewrites other commits on main (the box pushes clips too)."""
    git("config", "user.name", "tgef-bot"); git("config", "user.email", "tgef-bot@users.noreply.github.com")
    git("add", "-A", "data")
    if git("diff", "--cached", "--quiet").returncode != 0:
        git("commit", "-qm", "state")
        for _ in range(3):
            if git("pull", "-q", "--rebase", "origin", "main").returncode != 0:
                git("rebase", "--abort")
                dd = os.path.join(ROOT, "data")
                keep = {n: open(os.path.join(dd, n), "rb").read() for n in os.listdir(dd) if os.path.isfile(os.path.join(dd, n))}
                git("fetch", "-q", "origin", "main")
                git("reset", "-q", "--hard", "origin/main")       # take remote main as-is, then re-apply only our data files
                for n, b in keep.items(): open(os.path.join(dd, n), "wb").write(b)
                git("add", "-A", "data")
                if git("diff", "--cached", "--quiet").returncode == 0: return
                git("commit", "-qm", "state")
            if git("push", "-q", "origin", "HEAD:main").returncode == 0: return
        log("Q:pushfail")

def mark(fid, **kw):
    if not fid: return
    from common import load_enc, save_enc
    st = load_enc("data/state.enc", {})
    st.setdefault("plans", {}).setdefault(fid, {}).update(kw)
    save_enc("data/state.enc", st)

def step(script, extra_env, n):
    """Run a repo script as a child process (fixed path, no shell); echo its coded output; report whether auth failed."""
    env = {**os.environ, **extra_env}
    p = subprocess.Popen([sys.executable, "-u", os.path.join(ROOT, script)], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    auth = False; cap = False; global LAST_E
    for line in p.stdout:
        print(line, end="", flush=True)
        ls = line.strip()
        if ls == "E:auth": auth = True
        elif ls == "E:cap": cap = True
        if ls.startswith("E:"): LAST_E = ls[2:]
    rc = p.wait()
    for src in ("report_fetch.enc", "report_render.enc", "final.enc", "contact.enc"):
        if os.path.exists(os.path.join(ROOT, src)):
            os.replace(os.path.join(ROOT, src), os.path.join(ROOT, src.replace(".enc", f"_{n}.enc")))
    return rc, auth, cap

LAST_E = ""
# BiBi Dec 18: a failed job is skipped, he gets a short Hinglish note in Saved Messages, and the batch goes on.
WHY_MSG = {"nomedia": "teeno bots pe file nahi mili (ya English audio wali file nahi mili)",
           "nomedia_any": "teeno bots pe file nahi mili",
           "noeng": "file mein asli English audio nahi mila (sirf Hindi/Japanese tha; anime ke liye Japanese audio + English subtitles bhi file ke andar nahi the)",
           "qa": "final video auto-check pass nahi kar paya, isliye galat video upload nahi kiya",
           "fetch": "file laate waqt error aaya", "dlg": "dialogue match nahi hua, isliye galat scene upload nahi kiya",
           "lowres": "file ki quality kam thi", "song": "song Skywalker Songs group mein nahi mila",
           "hsub": "file mein burned-in (hardcoded) subtitles the",
           "credits": "credits / intro / logo / trailer footage hatane ke liye clean replacement nahi mila",
           "timeout": "file bahut slow ya corrupt thi (timeout ho gaya)",
           "render": "edit banate waqt error aaya", "auth": "Telegram login issue", "cap": "aaj ki bot search limit khatam"}

MAX_FILE_RETRIES = 2   # on noeng/dlg/lowres/hsub, skip the bad file and try up to 2 alternate files/bots

def _lang_free(plan):
    try:
        from common import is_language_free
        return is_language_free(plan)
    except Exception:
        return (plan or {}).get("mode") == "music_only"

def tell_fail(plan, why):
    """Private note to the owner's own Saved Messages (never in public logs)."""
    if why == "nomedia" and _lang_free(plan): why = "nomedia_any"
    t = plan.get("title") or "Edit"
    eps = plan.get("episodes") or []
    if eps: t += f" S{int(plan.get('season') or 1):02d}E{int(eps[0]):02d}"
    msg = f"❌ Skip: {t} — {WHY_MSG.get(why, WHY_MSG['render'])}. Agla edit chal raha hai."
    subprocess.run([sys.executable, os.path.join(ROOT, "scripts/notify.py"), msg], cwd=ROOT)

def cleanup():
    subprocess.run(["rm", "-rf", "work", "final.mp4", "plan.json", "render_blob.txt", "dl_tmp.bin", "contact.png", "fail_code.txt", "fail_src_ids.json", "last_pick.json", "dead_bots.json"], cwd=ROOT)

def _blacklist_vault_ids(key, bad_ids):
    if not bad_ids: return
    try:
        from common import load_enc, save_enc
        st = load_enc("data/state.enc", {})
        cur = set(st.get(key) or [])
        cur.update(int(x) for x in bad_ids)
        st[key] = sorted(cur)[-500:]
        save_enc("data/state.enc", st)
    except Exception:
        pass

def _in_vault_index(st, plan):
    """True when every episode/movie of plan already has an entry in state.vault_index."""
    idx = (st or {}).get("vault_index") or {}
    if not idx:
        return False
    try:
        from common import norm
    except Exception:
        norm = lambda x: re.sub(r"[^a-z0-9]+", " ", str(x or "").lower()).strip()
    title = norm(plan.get("title") or "")
    yr = str(plan.get("year") or "")
    eps = plan.get("episodes") or [None] if plan.get("content_type") != "movie" else [None]
    sea = int(plan.get("season") or 1)
    for ep in eps:
        tag = f"S{sea:02d}E{int(ep):02d}" if ep is not None else ""
        k1 = f"{title}|{yr}|{tag}"
        k2 = f"{title}|{tag}"
        if not (idx.get(k1) or idx.get(k2)):
            return False
    return True

def _file_in_vault_hint(st, f):
    """Fast vault-first priority hint without downloading Drive JSON: matches saved title or filename against vault_index."""
    idx = (st or {}).get("vault_index") or {}
    if not idx:
        return False
    try:
        from common import norm
    except Exception:
        norm = lambda x: re.sub(r"[^a-z0-9]+", " ", str(x or "").lower()).strip()
    rec = ((st or {}).get("plans") or {}).get(f.get("id") or "") or {}
    saved_t = norm(rec.get("title") or "")
    fname_n = norm(f.get("name") or "")
    for k in idx:
        t = (str(k).split("|", 1)[0] or "").strip()
        if len(t) < 4:
            continue
        if saved_t and (t == saved_t or t in saved_t):
            return True
        if fname_n and t in fname_n:
            return True
    return False

def process(plan, fid, n, state_marks=True, dead_bots=None, vault_only=False):
    """fetch -> render for one validated plan, with automatic alternate-file retry on noeng/dlg/lowres.
    returns (ok, reason, auth_failed, cap_hit)."""
    global LAST_E
    skip_vault_ids = set()
    skip_pick_hashes = set()
    last_code = "render"
    for try_idx in range(MAX_FILE_RETRIES + 1):
        cleanup()
        try:
            from common import is_anime
            if is_anime(plan): plan["allow_jpn_esub"] = True    # BiBi Dec 21: anime -> Japanese audio + ESUB allowed
        except Exception:
            pass
        json.dump(plan, open(os.path.join(ROOT, "plan.json"), "w"))
        LAST_E = ""
        fetch_env = {"INLINE_RENDER": "1"}
        if vault_only:
            fetch_env["VAULT_ONLY"] = "1"
        if dead_bots:
            fetch_env["SKIP_BOTS"] = ",".join(sorted(dead_bots))
        if skip_vault_ids:
            fetch_env["SKIP_VAULT_IDS"] = ",".join(str(x) for x in sorted(skip_vault_ids))
        if skip_pick_hashes:
            fetch_env["SKIP_PICK_HASHES"] = ",".join(sorted(skip_pick_hashes))
        rc, auth, cap = step("userbot/fetch.py", fetch_env, n)
        if dead_bots is not None:
            try:
                db_p = os.path.join(ROOT, "dead_bots.json")
                if os.path.exists(db_p):
                    dead_bots.update(str(x) for x in json.load(open(db_p)) if x)
            except Exception:
                pass
        if rc != 0 or not os.path.exists(os.path.join(ROOT, "render_blob.txt")):
            cleanup()
            if not auth and (LAST_E == "nomedia" or cap) and try_idx == 0:
                try:
                    import yt_fallback as YTF
                    yt_out = os.path.join(ROOT, "work", f"yt_src_{n}.mp4")
                    yt_ok, yt_st = YTF.resolve_for_plan(plan, yt_out)
                    log(f"YT:{yt_st}")
                    if yt_ok and os.path.exists(yt_out):
                        from common import enc_bytes
                        yt_blob = enc_bytes(json.dumps({
                            "plan": plan,
                            "vault_ids": {},
                            "local_srcs": {"main": yt_out},
                            "yt_fallback": True,
                            "artifact": os.environ.get("WANT_ARTIFACT") == "1",
                        }).encode()).decode()
                        rc_r, auth_r, _ = step("scripts/render.py", {"RENDER_BLOB": yt_blob}, n)
                        if os.path.exists(yt_out):
                            try: os.remove(yt_out)
                            except Exception: pass
                        if rc_r == 0:
                            cleanup()
                            return True, "", auth_r, False
                    elif yt_st == "queued":
                        return False, "yt_wait", False, False
                except Exception as e:
                    log(f"YT:err:{type(e).__name__}")
            if try_idx > 0 and (LAST_E == "nomedia" or cap) and last_code in WHY_MSG:
                return False, last_code, auth, cap
            return False, ("auth" if auth else "cap" if cap else "nomedia" if LAST_E == "nomedia" else "fetch"), auth, cap
        blob = open(os.path.join(ROOT, "render_blob.txt")).read(); os.remove(os.path.join(ROOT, "render_blob.txt"))
        rc, auth, cap = step("scripts/render.py", {"RENDER_BLOB": blob}, n)
        if rc == 0:
            cleanup()
            return True, "", auth, False
        fc = os.path.join(ROOT, "fail_code.txt")
        code = open(fc).read().strip() if os.path.exists(fc) else ""
        last_code = code if code in WHY_MSG else "render"
        bad_ids = []
        try:
            fids_p = os.path.join(ROOT, "fail_src_ids.json")
            if os.path.exists(fids_p):
                bad_ids = [int(x) for x in json.load(open(fids_p))]
        except Exception:
            bad_ids = []
        if code == "lowres":
            _blacklist_vault_ids("vault_lowres", bad_ids)
        elif code == "noeng":
            _blacklist_vault_ids("vault_noeng", bad_ids)
            if plan.get("allow_jpn_esub"):   # anime: the render found no Japanese audio + English soft subtitles either
                _blacklist_vault_ids("vault_noesub", bad_ids)
        elif code == "hsub":
            _blacklist_vault_ids("vault_hsub", bad_ids)   # burned-in subtitles: never picked again
        elif code == "timeout":
            _blacklist_vault_ids("vault_timeout", bad_ids)   # slow/corrupt stream: skip and try alternate
        # On file-specific failure (noeng/dlg/lowres/hsub/timeout), skip this file and retry with the next candidate/bot
        if not auth and code in ("noeng", "dlg", "lowres", "timeout", "credits", "hsub") and try_idx < MAX_FILE_RETRIES:
            skip_vault_ids.update(bad_ids)
            try:
                lp = os.path.join(ROOT, "last_pick.json")
                if os.path.exists(lp):
                    ph = json.load(open(lp)).get("pick_hash")
                    if ph: skip_pick_hashes.add(str(ph))
            except Exception:
                pass
            log(f"Q:retry:{code}:{try_idx + 1}")
            continue
        cleanup()
        return False, ("auth" if auth else last_code), auth, False
    cleanup()
    return False, last_code, False, False

def run_preflight(plan, n, note):
    """pre-download check/auto-fix (preflight.py). Any error -> plan unchanged, never blocks."""
    try:
        import preflight as PF
        plan, verdict, info = PF.preflight_plan(plan)
        note(stage="preflight", n=n, verdict=verdict, fixes=info.get("fixes"))
        return plan, verdict
    except Exception as e:
        log(f"PF:x:{type(e).__name__}")
        return plan, "ok"

def run():
    from common import load_enc, save_enc, note, write_report, dec_bytes
    from plan_tools import extract_json, validate, is_duplicate
    summary = {"done": 0, "failed": 0, "dup": 0, "invalid": 0}
    n = 0; halted = False; budget_hit = False; more_work = False; fail_notes = []   # blob batches never filled this -> UnboundLocalError turned the run red
    blob = os.environ.get("PLAN_BLOB", "").strip()
    if blob:                                           # manual: one encrypted plan, no Drive
        data = json.loads(dec_bytes(blob.encode()))
        batch = data if isinstance(data, list) else [data]       # several plans in one blob -> strictly one after another
        for pl in batch[:8]:
            n += 1
            try: plan = validate(pl)
            except Exception as e:
                note(stage="queue", invalid=str(e)[:300]); summary["invalid"] += 1; log(f"Q:{n}:invalid"); continue
            plan, pfv = run_preflight(plan, n, note)
            if pfv == "banned":
                summary["invalid"] += 1; log(f"Q:{n}:banned"); continue
            ok, why, auth, cap = process(plan, None, n)
            log(f"Q:{n}:{'done' if ok else 'fail:' + why}"); summary["done" if ok else "failed"] += 1
            if not ok: tell_fail(plan, why)
            if auth: halted = True; break
            if cap: summary["cap"] = summary.get("cap", 0) + 1   # bot-search cap: next plan may still be in the vault
    else:
        retry_failed = os.environ.get("RETRY_FAILED") == "1"
        d, files = list_drive()
        if files is None: return 0
        st = load_enc("data/state.enc", {}); st = migrate(st, files); save_enc("data/state.enc", st)
        tried = set(); t_start = time.time(); fail_notes = []; dead_bots = set()
        sweep_failed_uploads(d, files)
        while not halted:
            if n and int(os.environ.get("MAX_ITEMS") or 0) and n >= int(os.environ.get("MAX_ITEMS")):
                log("Q:max"); break
            if n and (time.time() - t_start) > JOB_BUDGET:
                log("Q:budget"); budget_hit = True; break
            st = load_enc("data/state.enc", {})
            todo = [f for f in unprocessed(st, files, retry_failed=retry_failed) if (f["id"], f["mt"]) not in tried
                    and (not os.environ.get("ONLY_NAME") or os.environ["ONLY_NAME"].lower() in f["name"].lower())]
            if not todo:                               # plans dropped while we were busy -> pick them up too
                d, files = list_drive()
                todo = [f for f in unprocessed(st, files, retry_failed=retry_failed) if (f["id"], f["mt"]) not in tried
                    and (not os.environ.get("ONLY_NAME") or os.environ["ONLY_NAME"].lower() in f["name"].lower())]
                if not todo: break
            todo.sort(key=lambda x: 0 if _file_in_vault_hint(st, x) else 1)
            f = todo[0]; tried.add((f["id"], f["mt"])); n += 1
            att = attempts_for(st, f, retry_failed=retry_failed) + 1
            mark(f["id"], mt=f["mt"], status="running", attempts=att, name=f["name"]); push_state()
            log(f"Q:{n}:start a{att}")
            raw, rerr = None, None
            for _try in range(4):                      # network hiccup (broken pipe / SSL EOF) is not a bad plan
                try: raw = read_text(d, f); break
                except Exception as e: rerr = e; time.sleep(5 * (_try + 1))
            if raw is None:
                mark_final_failure(f["id"], f["name"], None, "failed", "fetch"); note(stage="queue", file=f["name"], read_error=str(rerr)[:300])
                summary["failed"] += 1; fail_notes.append(f"{f['name']} (Drive read)"); log(f"Q:{n}:readfail"); push_state(); continue
            try:
                plan = extract_json(raw)
                plan = validate(plan)
            except Exception as e:
                mark_final_failure(f["id"], f["name"], raw, "invalid", "schema"); note(stage="queue", file=f["name"], invalid=str(e)[:300])
                summary["invalid"] += 1; fail_notes.append(f"{f['name']} (bad JSON)"); log(f"Q:{n}:invalid"); push_state(); continue
            sha = sha_of(raw)
            mark(f["id"], sha256=sha, name=f["name"], title=plan.get("title") or "")
            if not os.environ.get("ONLY_NAME") and content_dup(load_enc("data/state.enc", {}), f, sha):
                mark(f["id"], status="dup", reason="same_content"); summary["dup"] += 1; log(f"Q:{n}:dup:content"); push_state(); continue
            if not os.environ.get("ONLY_NAME") and is_duplicate(plan, load_enc("data/history.enc", {})):
                mark(f["id"], status="dup", reason="history"); summary["dup"] += 1; log(f"Q:{n}:dup"); push_state(); continue
            if cooldown_on():
                until = title_cooldown_until(load_enc("data/state.enc", {}), load_enc("data/history.enc", {}), plan["title"])
                if until:
                    mark(f["id"], status="retry", attempts=att - 1, reason="cooldown", cool_until=int(until))
                    log(f"Q:{n}:cooldown"); push_state(); continue
            st_now = load_enc("data/state.enc", {})
            today_iso = datetime.date.today().isoformat()
            # BiBi Dec 24: daily bot limit is 200. An earlier cap today must not keep searches vault-only while under 200.
            used_today = int(st_now.get("dms") or 0) if st_now.get("day") == today_iso else 0
            capped_today = st_now.get("cap_day") == today_iso and used_today >= 200
            if capped_today and not _in_vault_index(st_now, plan):
                try:
                    import preflight as PF
                    pfv = "banned" if PF.is_banned(plan) else "ok"
                except Exception:
                    pfv = "ok"
                if pfv != "banned":
                    log("PF:skip:cap")
            else:
                plan, pfv = run_preflight(plan, n, note)      # seconds, before any Telegram download
            if pfv == "banned":
                mark_final_failure(f["id"], f["name"], raw, "invalid", "banned")
                summary["invalid"] += 1; log(f"Q:{n}:banned"); push_state(); continue
            plan.setdefault("date", today_iso)
            note(stage="queue", n=n, title=plan["title"])
            ok, why, auth, cap = process(plan, f["id"], n, dead_bots=dead_bots, vault_only=capped_today)
            if ok:
                mark(f["id"], status="done", reason="", sha256=sha, name=f["name"], fp_pending=False); summary["done"] += 1; log(f"Q:{n}:done")
                st = load_enc("data/state.enc", {}); save_enc("data/state.enc", record_title_done(st, plan["title"]))
            elif why == "yt_wait":                     # queued for box YouTube clip fetch: refund attempt, retry next run
                mark(f["id"], status="retry", attempts=att - 1, reason="yt_wait")
                log(f"Q:{n}:yt_wait")
            elif auth:                                 # not the plan's fault: don't burn an attempt, stop, back off
                mark(f["id"], status="retry", attempts=att - 1, reason="auth")
                st = load_enc("data/state.enc", {}); st["auth_fail"] = int(time.time()); save_enc("data/state.enc", st)
                log(f"Q:{n}:auth"); halted = True
            elif cap:                                  # daily bot-search cap: record cap_day; refund attempt only if no render failed
                st = load_enc("data/state.enc", {}); st["cap_day"] = today_iso; save_enc("data/state.enc", st)
                summary["cap"] = summary.get("cap", 0) + 1
                if why == "cap":
                    mark(f["id"], status="retry", attempts=att - 1, reason="cap")
                    log(f"Q:{n}:cap")
                else:
                    final = att >= MAX_ATTEMPTS
                    if final: mark_final_failure(f["id"], f["name"], raw, "failed", why)
                    else: mark(f["id"], status="retry", reason=why)
                    summary["failed"] += final; log(f"Q:{n}:fail:{why}:a{att}")
                    tell_fail(plan, why)
                    if final: fail_notes.append(f"{f['name']} ({why})")
            else:
                final = att >= MAX_ATTEMPTS
                if final: mark_final_failure(f["id"], f["name"], raw, "failed", why)
                else: mark(f["id"], status="retry", reason=why)
                summary["failed"] += final; log(f"Q:{n}:fail:{why}:a{att}")
                tell_fail(plan, why)
                if final: fail_notes.append(f"{f['name']} ({why})")
            push_state()
        st = load_enc("data/state.enc", {})
        _, fresh = list_drive()
        more_work = should_continue(
            st, fresh if fresh is not None else files, tried,
            budget_hit=budget_hit, halted=halted, retry_failed=retry_failed,
            only_name=os.environ.get("ONLY_NAME", ""),
            max_items=int(os.environ.get("MAX_ITEMS") or 0),
            has_blob=False,
        )
    if not halted and (summary["failed"] or summary["dup"] or summary["invalid"]):
        extra = (" | " + ", ".join(fail_notes[:4])) if fail_notes else ""
        step_msg = f"EditFactory: done {summary['done']}, failed {summary['failed']}, dup {summary['dup']}, bad {summary['invalid']}{extra}"
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts/notify.py"), step_msg], cwd=ROOT)
    log("Q:end " + json.dumps(summary))
    set_more_work(more_work)
    write_report("report_plan_edit.enc")
    return 1 if halted else 0

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    try:
        if mode == "check":
            check(); sys.exit(0)
        sys.exit(run())
    except SystemExit: raise
    except Exception as e:
        log(f"E:queue:{type(e).__name__}")
        if mode == "check": set_output(0); sys.exit(0)   # transient Drive/API hiccup: skip this tick, no red run
        sys.exit(1)
