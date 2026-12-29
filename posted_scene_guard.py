"""Posted-scene guard: a new render must not show footage that is already on the channel.

Name keys (clip:/asset:/sha:) miss the same scene when two official clips overlap
(Dec 9-10: kungfupanda4_scene3 and _scene4 are different files with the same Po/Mr Ping
footage -> two near-identical Shorts went out). This compares the picture itself:
every posted render keeps a list of 256-bit centre dHashes (2 fps) in config/posted_render_fps.json;
a new render whose frames match one posted render for >= REPEAT_SHARE of its frames fails QC.
Pure data + ffmpeg; no network.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent
FP_FILE = REPO / "config" / "posted_render_fps.json"
FPS = 2
W, H = 17, 16         # 256-bit dHash of the picture centre (skips caption bars / blurred fill)
MATCH_BITS = 40       # distance for "same frame"
REPEAT_SHARE = 0.25   # this share of the new render's frames seen in ONE posted render = repeat
MIN_FRAMES = 8        # and at least this many matching frames
MIN_STD = 12.0        # skip near-flat frames (black, fades, plain cards)
VERSION = 2


def fingerprint(path: Path | str, fps: int = FPS) -> list[str]:
    vf = f"fps={fps},crop=iw*0.6:ih*0.36:iw*0.2:ih*0.33,scale={W}:{H},format=gray"
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True, timeout=600).stdout
    a = np.frombuffer(raw, dtype=np.uint8)
    n = a.size // (W * H)
    out = []
    for f in a[: n * W * H].reshape(n, H, W).astype(np.int16):
        if f.std() < MIN_STD:
            continue
        out.append(np.packbits(f[:, :-1] > f[:, 1:]).tobytes().hex())
    return out


def _bits(hs: list[str]) -> np.ndarray:
    return np.array([np.unpackbits(np.frombuffer(bytes.fromhex(h), np.uint8)) for h in hs], dtype=bool)


def load(path: Path | None = None) -> dict:
    try:
        d = json.loads((path or FP_FILE).read_text())
        if isinstance(d.get("renders"), dict) and d.get("version") == VERSION:
            return d
    except Exception:
        pass
    return {"version": VERSION, "renders": {}}


def save(db: dict, path: Path | None = None) -> None:
    p = path or FP_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(db, sort_keys=True, separators=(",", ":")) + "\n")


def _hits(new: np.ndarray, old: list[str]) -> int:
    if not len(new) or not old:
        return 0
    o = _bits(old)
    return int(((new[:, None, :] != o[None, :, :]).sum(2).min(1) <= MATCH_BITS).sum())


def find_repeat(hashes: list[str], db: dict | None = None, *, ignore: str = "") -> tuple[str, float]:
    """(posted render id, share) of the closest posted render if it is a repeat, else ('', best share)."""
    db = db if db is not None else load()
    new = _bits(hashes) if hashes else np.zeros((0, 240), bool)
    best, best_h = "", 0
    for rid, old in (db.get("renders") or {}).items():
        if rid == ignore:
            continue
        h = _hits(new, old)
        if h > best_h:
            best, best_h = rid, h
    s = best_h / len(hashes) if hashes else 0.0
    return (best, s) if s >= REPEAT_SHARE and best_h >= MIN_FRAMES else ("", s)


def check(path: Path | str, ignore: str = "") -> str | None:
    """QC issue text, or None."""
    hs = fingerprint(path)
    rid, s = find_repeat(hs, ignore=ignore)
    return f"repeats posted scene {rid} ({s:.0%} of frames)" if rid else None
