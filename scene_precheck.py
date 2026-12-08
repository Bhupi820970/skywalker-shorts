"""Source pre-check run by the clip fetcher (1st) before a clip is marked ready.

A render (3rd) fails with "No usable scenes after filtering" or "near-duplicate shot pair(s)"
when the source has too few clean, distinct shots. Checking that at fetch time means a weak
clip is rejected up front and the fetcher brings another one for the same title instead.

    ok, info = check(path)      # info = {"shots", "clean", "distinct", "reason"}
"""
from __future__ import annotations

import csv
import subprocess
import sys
import tempfile
from pathlib import Path

MIN_SHOT_S = 0.70        # same floor plan_edit uses (min_keep, non-relaxed)
MIN_DISTINCT = 12        # clean, visually distinct shots needed for an ~20-28 s edit
HARD_REASONS = {"empty_dark", "text_overlay"}
SUB_SAMPLES = 40         # frames checked for burned-in subtitles
SUB_MAX_FRAC = 0.30      # more than this share with text in the lower band = subtitled source
# Black bars the render cannot remove: it strips top/bottom letterbox only, so side bars
# (pillarbox / window-box) or bars that change size inside one clip end up as black edges or
# corners in the Short (the "no_crop" fails). Reject those at fetch time instead.
BAR_FRAC = 0.02          # a bar must cover >= 2% of the width/height to count
BAR_SIDE_MAX = 0.30      # side bars on more than 30% of bright frames = pillarboxed source
BAR_JUMP = 0.06          # top-bar size spread (p90 - p10) above 6% of height = changing bars
BRIGHT_MIN = 35          # dark frames are skipped (black scenery is not a bar)


def sample_frames(path: Path, samples: int = SUB_SAMPLES) -> list:
    """Evenly spaced (t, rgb) frames, skipping the first/last 3 s."""
    import scene_filter as sf
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, timeout=60)
    dur = float((r.stdout or "0").strip() or 0)
    if dur <= 6:
        return []
    ts = [3.0 + (dur - 6.0) * i / max(1, samples - 1) for i in range(samples)]
    return sf.grab_times(path, ts) or []


def _edge_run(profile, content_luma: float) -> int:
    """Leading entries of a luma profile that are black (below content_luma)."""
    n = 0
    for v in profile:
        if float(v) > content_luma:
            break
        n += 1
    return n


def bar_reason(frames) -> str:
    """'' when the clip's black bars are ones the render can strip; else why it must be rejected.
    frames: iterable of rgb arrays (or (t, rgb) pairs). Pure logic so tests need no video."""
    import numpy as np
    from letterbox import LB_CONTENT_LUMA
    bright, side, tops = 0, 0, []
    h = 0
    for fr in frames:
        if isinstance(fr, tuple):
            fr = fr[1]
        lum = np.asarray(fr, dtype=np.float32)
        if lum.ndim == 3:
            lum = lum.mean(axis=2)
        if lum.size < 400 or float(lum.mean()) < BRIGHT_MIN:
            continue
        bright += 1
        h, w = lum.shape
        cols, rows = lum.mean(axis=0), lum.mean(axis=1)
        left, right = _edge_run(cols, LB_CONTENT_LUMA), _edge_run(cols[::-1], LB_CONTENT_LUMA)
        if left >= BAR_FRAC * w and right >= BAR_FRAC * w:
            side += 1
        tops.append(_edge_run(rows, LB_CONTENT_LUMA))
    if bright < 8:
        return ""
    if side / bright > BAR_SIDE_MAX:
        return f"black side bars on {side}/{bright} frames (render cannot strip them)"
    t = np.asarray(tops, dtype=np.float32)
    spread = float(np.percentile(t, 90) - np.percentile(t, 10))
    if spread > BAR_JUMP * h and float(np.percentile(t, 90)) >= BAR_FRAC * h:
        return f"black bars change size inside the clip ({spread / h:.0%} of height)"
    return ""


def subtitle_frac(path: Path, samples: int = SUB_SAMPLES, got: list | None = None) -> float:
    """Share of evenly spaced frames with text in the lower 30% (burned-in subtitles).
    Full-frame text_det misses them; the lower band catches them (Black Clover 37/40, clean Gladiator 0/40)."""
    import numpy as np
    import text_det
    got = sample_frames(path, samples) if got is None else got
    if not got:
        return 0.0
    hits = 0
    for _t, fr in got:
        h = fr.shape[0]
        hits += bool(text_det.has_overlay_text(np.ascontiguousarray(fr[int(h * 0.70):]))[0])
    return hits / len(got)


def subtitled(path: Path, got: list | None = None) -> tuple[bool, str]:
    f = subtitle_frac(path, got=got)
    return f > SUB_MAX_FRAC, f"burned-in subtitles on {f:.0%} of sampled frames"


def shots(path: Path) -> list[tuple[float, float]]:
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run([sys.executable, "-m", "scenedetect", "-q", "-i", str(path),
                            "detect-content", "--threshold", "27", "list-scenes", "-o", td],
                           capture_output=True, text=True, timeout=900)
        hits = sorted(Path(td).glob("*-Scenes.csv"))
        if not hits:
            # No CSV = the detector did not run (module missing / crashed). That says nothing
            # about the clip, so never turn it into "0 clean shots"; fail loudly instead.
            raise RuntimeError(f"scenedetect failed (exit {r.returncode}): {(r.stderr or r.stdout or '')[-200:]}")
        rows = list(csv.reader(open(hits[0])))
    try:
        h = next(i for i, r in enumerate(rows) if r and r[0] == "Scene Number")
    except StopIteration:
        return []
    return [(float(r[3]), float(r[6])) for r in rows[h + 1:] if r and r[0].isdigit()]


def evaluate(spans, frames, detect, fingerprint, similar, min_distinct: int = MIN_DISTINCT) -> dict:
    """spans: [(start, end)], frames: {mid_t: rgb}. Pure logic so tests need no video."""
    long_ = [(s, e) for s, e in spans if e - s >= MIN_SHOT_S]
    clean_fps = []
    for s, e in long_:
        fr = frames.get(round((s + e) / 2, 3))
        if fr is None:
            continue
        if HARD_REASONS & set(detect(fr)):
            continue
        clean_fps.append(fingerprint(fr))
    distinct: list = []
    for fp in clean_fps:
        if not any(similar(fp, d) for d in distinct):
            distinct.append(fp)
    info = {"shots": len(long_), "clean": len(clean_fps), "distinct": len(distinct), "reason": "",
            "phash": [int(d["phash"]) for d in distinct if isinstance(d, dict) and d.get("phash") is not None]}
    if len(distinct) < min_distinct:
        info["reason"] = (f"only {len(distinct)} clean distinct shots (need {min_distinct}; "
                          f"{len(long_)} shots >= {MIN_SHOT_S}s, {len(clean_fps)} clean)")
    return info


def check(path: Path, min_distinct: int = MIN_DISTINCT) -> tuple[bool, dict]:
    import scene_filter as sf
    import similarity as sim
    got = sample_frames(path)
    subs, why = subtitled(path, got=got)
    if subs:
        return False, {"shots": 0, "clean": 0, "distinct": 0, "reason": why}
    why = bar_reason(got)
    if why:
        return False, {"shots": 0, "clean": 0, "distinct": 0, "reason": why}
    spans = shots(path)
    mids = [round((s + e) / 2, 3) for s, e in spans if e - s >= MIN_SHOT_S]
    frames = {}
    for i in range(0, len(mids), 40):
        for t, fr in sf.grab_times(path, mids[i:i + 40]):
            frames[round(t, 3)] = fr
    info = evaluate(spans, frames, sf.detect_frame, sim.fingerprint_frame, sim.fingerprints_similar, min_distinct)
    return not info["reason"], info


def fingerprints(path: Path) -> list[int]:
    """pHash of every clean, distinct shot (for the cross-clip duplicate-scene guard)."""
    import scene_filter as sf
    import similarity as sim
    spans = shots(path)
    mids = [round((s + e) / 2, 3) for s, e in spans if e - s >= MIN_SHOT_S]
    frames = {}
    for i in range(0, len(mids), 40):
        for t, fr in sf.grab_times(path, mids[i:i + 40]):
            frames[round(t, 3)] = fr
    return evaluate(spans, frames, sf.detect_frame, sim.fingerprint_frame, sim.fingerprints_similar, 0)["phash"]


if __name__ == "__main__":
    ok, info = check(Path(sys.argv[1]))
    print(("OK " if ok else "REJECT ") + str(info))
    raise SystemExit(0 if ok else 1)
