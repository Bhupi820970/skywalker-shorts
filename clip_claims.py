"""Shared register so several clip fetchers on the same box never take the same clip (BiBi t679u).

Every fetcher process (the box service's own run plus extra downloaders in other checkouts) uses
one file outside the repos, guarded by an OS file lock:
  videos: source video id -> pid of the fetcher working on it (a live claim; other fetchers skip it)
  done:   source video ids any fetcher already finished (accepted or rejected) -> never fetched twice
  names:  release asset names being uploaded right now -> no two fetchers pick the same scene number
  fps:    pHash fingerprints of every clip any fetcher uploaded -> same scene never uploaded twice
On a machine without the shared dir (GitHub runner) it just works for that one process.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

DIR = Path(os.environ.get("CLIP_SHARED_DIR") or "/workspace/skywalker-shared")
FILE = DIR / "clip_claims.json"
LOCK = DIR / "clip_claims.lock"
STALE_S = 4 * 3600        # a claim older than this (or whose pid died) is free again
DONE_KEEP_S = 14 * 86400  # finished video ids are remembered this long


def _alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except Exception:
        return True


def _live(ent: dict | None, now: float) -> bool:
    return bool(ent) and ent.get("pid") != os.getpid() and now - float(ent.get("t") or 0) < STALE_S \
        and _alive(ent.get("pid") or 0)


@contextmanager
def _state():
    DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a+") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = json.loads(FILE.read_text())
            if not isinstance(d, dict):
                d = {}
        except Exception:
            d = {}
        for k in ("videos", "done", "names", "fps"):
            if not isinstance(d.get(k), dict):
                d[k] = {}
        yield d
        now = time.time()
        d["done"] = {k: t for k, t in d["done"].items() if now - float(t or 0) < DONE_KEEP_S}
        tmp = FILE.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, sort_keys=True) + "\n")
        os.replace(tmp, FILE)


def claim_video(vid: str) -> bool:
    """True when this process may work on `vid`; False when another fetcher has it or finished it."""
    if not vid:
        return True
    now = time.time()
    with _state() as d:
        if vid in d["done"] or _live(d["videos"].get(vid), now):
            return False
        d["videos"][vid] = {"pid": os.getpid(), "t": now}
        return True


def finish_video(vid: str) -> None:
    if not vid:
        return
    with _state() as d:
        d["videos"].pop(vid, None)
        d["done"][vid] = time.time()


def reserve_name(slug: str, have: set[str], want: str = "") -> str:
    """Free `<slug>_sceneN_h264.mp4` (keeps `want` when still free) reserved for this process."""
    now = time.time()
    with _state() as d:
        taken = set(have) | {n for n, e in d["names"].items() if _live(e, now) or e.get("uploaded")}
        name = want if want and want not in taken else ""
        k = 1
        while not name:
            cand = f"{slug}_scene{k}_h264.mp4"
            if cand not in taken:
                name = cand
            k += 1
        d["names"][name] = {"pid": os.getpid(), "t": now}
        return name


def name_uploaded(name: str, hashes: list[int] | None) -> None:
    with _state() as d:
        d["names"][name] = {"pid": os.getpid(), "t": time.time(), "uploaded": True}
        if hashes:
            d["fps"][name] = [int(h) for h in hashes][:60]


def release_name(name: str) -> None:
    with _state() as d:
        e = d["names"].get(name) or {}
        if not e.get("uploaded"):
            d["names"].pop(name, None)


def shared_fingerprints() -> dict:
    with _state() as d:
        return {"clips": dict(d["fps"])}
