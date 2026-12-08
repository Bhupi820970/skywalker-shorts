#!/usr/bin/env python3
"""Pick which queue items to render this run (only due + still queued; capped).

A push that adds many ideas therefore renders only what is due soon, never all at once.
Cron pre-renders each slot on the official 8-slot IST grid (and any legacy 12:30/17:30 posts still
in the queue). Ahead window is 8 hours so a skipped cron cannot miss a slot; a 75-minute render is
finished well before upload. Existing Buffer-scheduled posts keep their original slot. Done items are never
re-rendered. Items in retry_queued are left to the auto-retry workflow unless stale.
"""
import glob, json, os, re, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / 'scripts'))
import backup_stock
import sourcing

IST = timezone(timedelta(hours=5, minutes=30))

def _status_for_backup(r):
    """retry_queued with an unrecoverable source error is treated as failed so the
    next backup topic can fill the slot instead of leaving it empty."""
    if not r:
        return None
    st = r.get("status")
    if st == "done" and backup_stock.is_old_edit(r):
        return None          # old-order render (not posted): re-rendered dialogue-first, never published
    if st != "retry_queued":
        return st
    err = " ".join(str(x or "") for x in (r.get("last_error"), r.get("detail")))
    try:
        if sourcing.is_unrecoverable_source_error(err):
            return "failed"
    except Exception:
        pass
    return st

def select_slot_backups(items, result_fn, pool, used, now, ahead, busy, past_h=6):
    """If every live queue item for a due slot is 'failed' and nothing is done,
    pick the next unused backup-pool topic for that slot. A failed backup does
    not consume the slot: the next pool item is tried so a YouTube post still goes out.
    """
    picks, used = [], set(used)
    slots = {}
    for i, it in items.items():
        if it.get("slot"):
            slots.setdefault(it["slot"], []).append(i)
    # Official IST times must appear even when the day's queue still has
    # leftover 12:30/17:30 and never added 13:30/18:30.
    try:
        import slot_times
        day0 = now.date()
        for d in range(0, 3):
            day = (day0 + timedelta(days=d)).isoformat()
            for hhmm in slot_times.official_times():
                iso = slot_times.slot_iso(day, hhmm)
                try:
                    dt = datetime.fromisoformat(iso)
                except Exception:
                    continue
                if now - timedelta(hours=past_h) <= dt <= now + timedelta(hours=ahead):
                    slots.setdefault(iso, [])
    except Exception as e:
        print(f"official slot scan skipped: {e}", file=sys.stderr)
    for slot_s, ids in sorted(slots.items()):
        try:
            slot = datetime.fromisoformat(slot_s)
        except Exception:
            continue
        if not (slot - now <= timedelta(hours=ahead) and now - slot <= timedelta(hours=past_h)):
            continue
        root = Path(os.environ.get("SKY_ROOT") or ".")
        if backup_stock.slot_is_covered(root, slot_s):
            continue
        st = [_status_for_backup(result_fn(i) or {}) for i in ids]
        live = [i for i in ids if items[i].get("status", "queued") == "queued"]
        if "done" in st:
            continue
        if live and any(_status_for_backup(result_fn(i) or {}) != "failed" for i in live):
            continue
        if not live:
            # Missing official slot: health assigns stock when any is ready.
            # Only fall back to an on-demand backup-pool render when stock is empty.
            if backup_stock.has_ready_stock(root):
                continue
        code = slot.strftime("%Y%m%d-%H%M")
        slot_status = {}
        for b in pool:
            slug = b["id"][len("backup-"):] if b["id"].startswith("backup-") else b["id"]
            rp = f"results/{code}-{slug}.json"
            if os.path.exists(rp):
                try:
                    br = json.load(open(rp))
                except Exception:
                    br = {}
                slot_status[b["id"]] = _status_for_backup(br)
                if br.get("backup_item"):
                    used.add(br["backup_item"])
                elif br.get("status") in ("done", "failed", "retry_queued"):
                    used.add(b["id"])
        if any(s == "done" for s in slot_status.values()):
            continue
        if any(s == "retry_queued" for s in slot_status.values()):
            continue
        cand = [b for b in pool if b["id"] not in used and sourcing.item_has_scene_source(b)]
        if not cand:
            print(f"::warning::slot {slot_s} failed and the backup pool is empty", file=sys.stderr)
            continue
        bid = f"{cand[0]['id']}@{code}"
        slug = cand[0]["id"][len("backup-"):] if cand[0]["id"].startswith("backup-") else cand[0]["id"]
        if bid not in busy and f"{code}-{slug}" not in busy:
            print(f"backup for failed slot {slot_s}: {bid}", file=sys.stderr)
            picks.append(bid)
            used.add(cand[0]["id"])
    return picks, used

TWIN_MAX = 2


def add_twins(pick, items, busy, cap):
    """One stock twin per upcoming slot id (max TWIN_MAX per run, never over cap, never a busy id,
    never the slot's own movie). Twins go right after their slot so both land in the same parallel pair."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__))))
    import backup_stock as bs
    slots = [i for i in pick if i in items][:TWIN_MAX]
    room = cap - len(pick)
    if not slots or room <= 0:
        return pick
    own = set()
    for i in slots:
        it = items.get(i) or {}
        own.add(re.sub(r"[^a-z0-9]+", "", str(it.get("slug") or i.split("-", 2)[-1]).lower()))
    for b in busy:   # a movie already rendering elsewhere is never doubled (same scenes = dup_scene)
        parsed = bs.parse_stock_id(b)
        if parsed:
            own.add(parsed[0])
        elif re.match(r"^\d{8}-\d{4}-", b):
            own.add(re.sub(r"[^a-z0-9]+", "", b.split("-", 2)[-1].lower()))
    want = min(len(slots), room)
    cands = bs.next_refill_ids(limit=want + len(busy), twin=True, exclude_slugs=own)
    twins = [t for t in cands if t not in busy and t not in pick][:want]
    out = list(pick)
    for slot_id, tw in zip(slots, twins):
        out.insert(out.index(slot_id) + 1, tw)
        print(f"twin render: {slot_id} + {tw}", file=sys.stderr)
    return out


def main():
    if os.environ.get("PLAN_NOW"):
        now = datetime.fromisoformat(os.environ["PLAN_NOW"])
        if now.tzinfo is None:
            now = now.replace(tzinfo=IST)
    else:
        now = datetime.now(IST)
    ahead = float(os.environ.get("RENDER_AHEAD_HOURS", "8"))
    cap = int(os.environ.get("MAX_PER_RUN", "4") or 4)
    force_ids = [x.strip() for x in os.environ.get("IDS", "").split(",") if x.strip()]
    retry_failed = os.environ.get("RETRY_FAILED", "false") == "true"
    items = {}
    for f in sorted(glob.glob("queue/*.json")):
        try:
            for it in json.load(open(f)):
                items[it["id"]] = it
        except Exception as e:  # malformed file: skip, do not crash the planner
            print(f"skip {f}: {e}", file=sys.stderr)

    def result(i):
        p = f"results/{i}.json"
        return json.load(open(p)) if os.path.exists(p) else None

    def stale_retry(r, hours=2):
        """Backup: if retry_queued was left hanging, cron may pick it up after 2h."""
        if not r or r.get("status") != "retry_queued":
            return False
        at = r.get("at") or ""
        try:
            # "YYYY-MM-DD HH:MM IST"
            dt = datetime.strptime(at.replace(" IST", ""), "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            return now - dt >= timedelta(hours=hours)
        except Exception:
            return True

    pick = []
    backups_only = os.environ.get("BACKUPS_ONLY", "").lower() in ("1", "true", "yes")
    if force_ids:
        # backup-<slug>@YYYYMMDD-HHMM and stock-<slug>-<nn> are not queue ids;
        # render_item expands both.
        pick = [i for i in force_ids if i in items or "@" in i or i.startswith("stock-")]
        # A queue item replaced/retired after the dispatch (e.g. it would repeat footage
        # already on the channel) must not render from the stale id list.
        gone = [i for i in pick if (items.get(i) or {}).get("status") in ("replaced", "retired", "cancelled")]
        if gone:
            print(f"skip replaced/retired ids: {gone}", file=sys.stderr)
        pick = [i for i in pick if i not in gone]
    elif backups_only:
        pass  # only the backup rule below should add ids
    else:
        # Upcoming and recently missed official slots fill the cap first.
        # Items more than PLAN_PAST_HOURS (default 6, same as late_post_hours)
        # in the past are only used as leftover-cap fillers, so a day of
        # late yesterday items cannot block today's 8 official slots.
        past_priority_h = float(os.environ.get("PLAN_PAST_HOURS", "6"))
        current, overdue = [], []
        for i, it in sorted(items.items(), key=lambda kv: kv[1].get("slot", "")):
            if it.get("status", "queued") != "queued":
                continue
            r = result(i)
            if r and r.get("status") == "done" and not backup_stock.is_old_edit(r):
                continue  # never re-render a finished item
            if r and r.get("status") == "done":
                print(f"re-render {i}: finished in the old order (song-only / talk in the middle), not posted; "
                      "making it dialogue-first", file=sys.stderr)
            if r and r.get("status") == "failed" and not retry_failed:
                continue
            if r and r.get("status") == "retry_queued" and not retry_failed and not stale_retry(r):
                continue  # auto-retry.yml handles these
            if not sourcing.item_has_scene_source(it):
                print(f"skip {i}: no official scene clips (trailers are not used)", file=sys.stderr)
                continue
            try:
                slot = datetime.fromisoformat(it["slot"])
            except Exception:
                continue
            if slot - now <= timedelta(hours=ahead) and now - slot <= timedelta(hours=24):
                if now - slot <= timedelta(hours=past_priority_h):
                    current.append(i)
                else:
                    overdue.append(i)
        pick = current + overdue
    # --- never start an id that another in-progress render run is already working on
    def in_flight():
        repo = os.environ.get("GITHUB_REPOSITORY")
        if not repo or not os.environ.get("GH_TOKEN"):
            return set()
        import subprocess
        busy = set()
        try:
            runs = json.loads(subprocess.run(
                ["gh", "api", f"repos/{repo}/actions/workflows/render.yml/runs?status=in_progress&per_page=20"],
                capture_output=True, text=True, timeout=30).stdout or "{}").get("workflow_runs") or []
            for r in runs:
                if str(r.get("id")) == os.environ.get("GITHUB_RUN_ID"):
                    continue
                jobs = json.loads(subprocess.run(["gh", "api", f"repos/{repo}/actions/runs/{r['id']}/jobs?per_page=50"],
                                                 capture_output=True, text=True, timeout=30).stdout or "{}").get("jobs") or []
                for j in jobs:
                    n = j.get("name") or ""
                    if n.startswith("render (") and j.get("status") != "completed":
                        busy.add(n[len("render ("):-1])
        except Exception as e:
            print(f"in-flight check skipped: {e}", file=sys.stderr)
        return busy

    busy = in_flight()
    if busy:
        print(f"in flight elsewhere (skipped): {sorted(busy)}", file=sys.stderr)
    pick = [i for i in pick if i not in busy]

    # --- backup rule: a slot whose queued items all ended 'failed' (nothing done) gets the next unused
    # item from config/backup_pool.json, rendered as <YYYYMMDD-HHMM>-<slug> for that slot. No slot is skipped.
    # A failed backup does not block the slot: the next unused pool topic is picked automatically.
    if not force_ids:
        try:
            pool = json.load(open("config/backup_pool.json")).get("items") or []
        except Exception:
            pool = []
        used = set()
        for f in glob.glob("results/*.json"):
            try:
                r = json.load(open(f))
            except Exception:
                continue
            if r.get("backup_item"):
                used.add(r["backup_item"])
        backups, used = select_slot_backups(items, result, pool, used, now, ahead, busy)
        for bid in backups:
            pick.insert(0, bid)

    # --- twin renders (BiBi Dec 6): each upcoming slot render runs next to a stock render of another movie.
    if not force_ids and os.environ.get("SKY_TWIN_RENDERS", "1") != "0":
        try:
            pick = add_twins(pick, items, busy, cap)
        except Exception as e:
            print(f"twin renders skipped: {e}", file=sys.stderr)

    pick = pick[:cap]
    print(f"now={now.isoformat()} ahead={ahead}h cap={cap} picked={pick}", file=sys.stderr)
    out = os.environ.get("GITHUB_OUTPUT")
    line = f"ids={json.dumps(pick)}\ncount={len(pick)}\nids_csv={','.join(pick)}\n"
    if out:
        open(out, "a").write(line)
    else:
        print(line)


if __name__ == "__main__":
    main()
