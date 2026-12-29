"""Cross-clip duplicate-scene guard for the clip fetcher (1st).

Names and video ids cannot catch the same scene re-uploaded by another channel (or cut a bit
differently), so a posted scene could come back under a new asset name. Every clip the fetcher
uploads stores the pHash of its clean, distinct shots in config/clip_fingerprints.json; a new clip
whose shots mostly match one existing clip is the same scene and is rejected before upload.

    db = load(); dup = find_duplicate(hashes, db); record(db, asset, hashes); save(db)
"""
from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parent
FP_FILE = REPO / "config" / "clip_fingerprints.json"
MATCH_BITS = 6        # pHash distance for "same shot" (similarity.PHASH_HARD is 8; stricter here)
DUP_SHARE = 0.5       # this share of the new clip's shots seen in ONE old clip = same scene
MIN_SHOTS = 4         # too few shots to judge -> never call it a duplicate


def _ham(a: int, b: int) -> int:
    return bin((int(a) ^ int(b)) & 0xFFFFFFFFFFFFFFFF).count("1")


def load(path: Path | None = None) -> dict:
    p = path or FP_FILE
    try:
        d = json.loads(p.read_text())
        return d if isinstance(d, dict) and isinstance(d.get("clips"), dict) else {"clips": {}}
    except Exception:
        return {"clips": {}}


def save(db: dict, path: Path | None = None) -> None:
    p = path or FP_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(db, indent=0, sort_keys=True) + "\n")


def record(db: dict, asset: str, hashes: list[int]) -> None:
    if asset and hashes:
        db.setdefault("clips", {})[asset] = [int(h) for h in hashes][:60]


def find_duplicate(hashes: list[int], db: dict, *, ignore: str = "") -> str:
    """Asset name of an existing clip showing the same scene, or ''."""
    hs = [int(h) for h in hashes or []]
    if len(hs) < MIN_SHOTS:
        return ""
    best, best_share = "", 0.0
    for asset, old in (db.get("clips") or {}).items():
        if asset == ignore or not old:
            continue
        hit = sum(1 for h in hs if any(_ham(h, o) <= MATCH_BITS for o in old))
        share = hit / len(hs)
        if share > best_share:
            best, best_share = asset, share
    return best if best_share >= DUP_SHARE else ""
