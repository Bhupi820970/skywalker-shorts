"""Per-source scan cache (BiBi Dec 6): scene detect/score + logo/text scan run once per exact source file.

Safety: the key is the sha256 of the exact source bytes + crop + stabilize flag + a hash of every detector's
code. Any change to the clip or to a detector gives a new key, so a cached result is always what a fresh scan
of the same bytes would give. A logo scan is cached only when it finished ok (a failed/quota Gemini scan is
never cached). Our own captions are never part of a source, and the final per-frame auto_qc on the finished
Short still runs every time, so a logo, watermark or burned-in text can never slip through via the cache.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path

VERSION = 1
DETECTOR_FILES = ("scene_filter.py", "logo_guard.py", "sky_fx.py", "similarity.py", "scan_cache.py")
REPO = Path(__file__).resolve().parent


def cache_dir() -> Path:
    return Path(os.environ.get("SKY_SCAN_CACHE") or (Path.home() / ".cache" / "sky_scan"))


def file_sha(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def code_hash(funcs=()) -> str:
    h = hashlib.sha256(f"v{VERSION}".encode())
    for name in DETECTOR_FILES:
        p = REPO / name
        h.update(name.encode())
        h.update(p.read_bytes() if p.exists() else b"-")
    for fn in funcs:
        try:
            h.update(inspect.getsource(fn).encode())
        except Exception:
            h.update(repr(fn).encode())
    return h.hexdigest()


def make_key(src: Path, *, crop, stabilize: bool, funcs=()) -> str | None:
    try:
        parts = [file_sha(Path(src)), json.dumps(crop, sort_keys=True, default=str), str(bool(stabilize)),
                 code_hash(funcs)]
    except Exception:
        return None
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:40]


def _path(key: str) -> Path:
    return cache_dir() / f"{key}.json"


def load(key: str | None) -> dict:
    if not key:
        return {}
    try:
        d = json.loads(_path(key).read_text())
        return d if d.get("key") == key else {}
    except Exception:
        return {}


def save(key: str | None, **fields) -> None:
    if not key:
        return
    try:
        d = load(key) or {"key": key}
        d.update(fields)
        cache_dir().mkdir(parents=True, exist_ok=True)
        tmp = _path(key).with_suffix(".tmp")
        tmp.write_text(json.dumps(d, default=str))
        tmp.replace(_path(key))
    except Exception as e:
        print(f"  scan cache save skipped: {type(e).__name__}: {e}")


def apply_logo_hits(scenes: list[dict], hits: dict) -> None:
    """Same effect as logo_guard.scan_scenes on the scenes still usable."""
    for s in scenes:
        if s.get("skip"):
            continue
        k = f"{float(s['start']):.2f}-{float(s['end']):.2f}"
        if k in (hits or {}):
            s["skip"] = True
            s["reason"] = s["card_reason"] = "gemini_logo"
            s["logo"] = hits[k][:3]
            s["score"] = 0
