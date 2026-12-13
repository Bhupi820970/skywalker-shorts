#!/usr/bin/env python3
"""Swap upcoming queue items whose topic has no fresh footage BEFORE they render (2 Dec 2026).

Why: footage_refill.py already listed `queue_topics_without_fresh_clips` (pathaan, twisters, zootopia,
...) but nothing acted on it, so those slots burned the whole render time budget on "No usable
scenes after filtering" / "no unused official source left" and went empty. This runs from
slot-guardian every 15 min: any movable queued item (rebalance_queue.movable: no result yet, >= 3 h away) whose topic has fewer
than CLIPS_PER_VIDEO fresh (unposted, unquarantined) scene clips gets the next official same-format
title that does have them (title_swap.apply_title_swap keeps id/slot). Idempotent, never touches an
item that is rendering/done/published, never schedules the same topic twice in the window.

  python3 scripts/queue_repair.py [--days 3] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "scripts")]

import footage_refill as FR  # noqa: E402
import title_swap  # noqa: E402
import rebalance_queue as RQ  # noqa: E402
import variety  # noqa: E402
import english_only  # noqa: E402

LEAD_H = 6.0



def slot_dt(item: dict) -> datetime | None:
    try:
        return datetime.strptime(str(item["id"])[:13], "%Y%m%d-%H%M").replace(tzinfo=FR.IST)
    except Exception:
        return None


MOVIE_MAX_POSTS = 5  # BiBi t197u: a movie gives up to 4-5 edits; anime/cartoon/webseries can give many


def posted_title_keys(root: Path) -> tuple[set[str], set[str]]:
    """BiBi t196u: titles MAY repeat with a new scene (fresh clips are already scene-checked);
    only a movie that already has MOVIE_MAX_POSTS posts is not swapped in again."""
    items = {}
    for f in (root / "queue").glob("*.json"):
        try:
            for it in json.loads(f.read_text()):
                if isinstance(it, dict) and it.get("id"):
                    items[it["id"]] = it
        except Exception:
            pass
    n: dict[str, int] = {}
    for f in (root / "results").glob("*.json"):
        try:
            r = json.loads(f.read_text())
        except Exception:
            continue
        it = items.get(r.get("id") or f.stem)
        if r.get("status") != "done" or not it or str(it.get("id", "")).startswith(("demo-", "backup-")):
            continue
        if str(it.get("pillar", "")).lower() in ("movie", "hollywood"):
            sl = title_swap.title_slug(it)
            n[sl] = n.get(sl, 0) + 1
    return {s for s, k in n.items() if k >= MOVIE_MAX_POSTS}, set()


def pick_candidate(item: dict, root: Path, inv: dict[str, int], scheduled: set[str],
                   need: int, day_franchises: set[str] | None = None, relaxed: bool = False) -> dict | None:
    """One pass over the official pool (next_fallback_item costs ~5 s per call): same format first."""
    blocked = set(scheduled) | title_swap.item_keys(item)
    if not relaxed:
        try:
            blocked |= title_swap.recently_used_slugs(root)
        except Exception:
            pass
    try:
        pk, pf = posted_title_keys(root)
    except Exception:
        pk, pf = set(), set()
    blocked |= pk
    pool = [c for c in title_swap._load_pool(root)
            if inv.get(title_swap.title_slug(c), 0) >= need and not (title_swap.item_keys(c) & blocked)
            and variety.franchise(c) not in pf]
    day_franchises = {f for f in (day_franchises or set()) if f}
    pool = [c for c in pool if variety.franchise(c) not in day_franchises]  # HARD: one franchise per IST day
    if not pool:
        return None
    fmt = title_swap.item_format(item, root=root)
    same = [c for c in pool if title_swap.item_format(c, root=root) == fmt]
    cands = same or [c for c in pool if title_swap.item_format(c, root=root) != "gta6"] or pool
    # BiBi t227u/t229u: the anime/movie mix wins over clip count -> inventory only breaks ties
    cands.sort(key=lambda c: -inv.get(title_swap.title_slug(c), 0))
    try:
        cands.sort(key=title_swap.variety_ranker(item, root))
    except Exception:
        pass
    return cands[0]


def repair(root: Path, inv: dict[str, int], days: int = 3, now: datetime | None = None,
           need: int = FR.CLIPS_PER_VIDEO) -> list[dict]:
    now = now or FR.now_ist()
    files = [root / "queue" / f"{(now + timedelta(days=i)).strftime('%Y-%m-%d')}.json" for i in range(days)]
    loaded = {f: FR._load(f, []) for f in files if f.exists()}
    scheduled: set[str] = set()
    for items in loaded.values():
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict):
                scheduled |= title_swap.item_keys(it)
    changes = []
    for f, items in loaded.items():
        if not isinstance(items, list):
            continue
        dirty = False
        for it in items:
            # same rule as rebalance_queue: queued, no results/<id>.json (never rendered, not rendering),
            # slot >= now + 3h, not a demo -> never touches anything in flight
            if not RQ.movable(root, it, now):
                continue
            dt = slot_dt(it)
            # render.yml picks slots up to ~4 h early and commits results/ only when the run ends,
            # so a slot < LEAD_H away may be mid-render with no result file yet: leave it alone.
            if dt is None or dt < now + timedelta(hours=LEAD_H):
                continue
            slug = title_swap.title_slug(it)
            indian = english_only.is_non_english(it)  # BiBi Dec 8: Hindi/Indian titles always get swapped out
            if inv.get(slug, 0) >= need and not indian:
                continue
            day_fr = {variety.franchise(x) for x in items if isinstance(x, dict) and x is not it}
            cand = pick_candidate(it, root, inv, scheduled, need, day_fr)
            if not cand:
                # BiBi t196u: titles may repeat with NEW scenes -> a title already queued elsewhere can fill
                # this slot too if it has fresh clips for both (never the same day / same franchise that day)
                cand = pick_candidate(it, root, inv, set(), need * 2, day_fr, relaxed=True)
            if not cand:
                if indian:  # never render it; slot-guardian covers the empty slot from stock
                    it["status"], it["retired_reason"] = "retired", "Hindi/Indian title (BiBi: English only)"
                    dirty = True
                changes.append({"id": it["id"], "from": slug, "to": None, "fresh": inv.get(slug, 0)})
                continue
            title_swap.apply_title_swap(it, cand, reason=(f"queue_repair: {slug} is Hindi/Indian (BiBi: English only)" if indian
                                                   else f"queue_repair: {slug} had {inv.get(slug, 0)} fresh clips"))
            new = title_swap.title_slug(it)
            scheduled |= title_swap.item_keys(it)
            inv[new] = max(0, inv.get(new, 0) - need)  # these clips are now spoken for
            changes.append({"id": it["id"], "from": slug, "to": new, "fresh": inv.get(new, 0)})
            dirty = True
        if dirty:
            f.write_text(json.dumps(items, indent=1, ensure_ascii=False) + "\n")
    return changes


def edit_ready_inventory(inv: dict[str, int], fresh, root: Path) -> dict[str, int]:
    """BiBi t194u: a title is renderable only with a talk clip (act 1) AND an action clip (act 2 montage).
    Titles 1st has scanned that lack one count as 0 fresh, so their slot is swapped before it fails."""
    try:
        kinds = json.loads((root / "config" / "clip_kinds.json").read_text()).get("assets") or {}
    except Exception:
        return inv
    by: dict[str, set] = {}
    for a in fresh:
        k = kinds.get(a)
        if k and "_scene" in a:
            by.setdefault(a.split("_scene")[0], set()).add(k)
    out = dict(inv)
    for slug, ks in by.items():
        if not {"talk", "action"} <= ks:
            out[slug] = 0
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    assets = FR.release_assets()
    if assets is None:
        print("queue_repair: release asset list unavailable -> no changes")
        return 0
    fresh = FR.fresh_assets(assets, REPO)
    inv = edit_ready_inventory(FR.inventory(fresh), fresh, REPO)
    if a.dry_run:
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            shutil.copytree(REPO / "queue", Path(td) / "queue")
            for sub in ("config", "results", "data"):
                if (REPO / sub).exists():
                    (Path(td) / sub).symlink_to(REPO / sub)
            ch = repair(Path(td), inv, a.days)
    else:
        try:
            added = title_swap.persist_logo_quarantine(REPO)
            if added:
                print(f"queue_repair: {len(added)} logo clip(s) quarantined for good: {', '.join(added)[:400]}")
        except Exception as e:
            print(f"queue_repair: logo quarantine skipped ({e})")
        ch = repair(REPO, inv, a.days)
    print(json.dumps({"queue_repair": ch}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
