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


def subtitle_frac(path: Path, samples: int = SUB_SAMPLES) -> float:
    """Share of evenly spaced frames with text in the lower 30% (burned-in subtitles).
    Full-frame text_det misses them; the lower band catches them (Black Clover 37/40, clean Gladiator 0/40)."""
    import numpy as np
    import scene_filter as sf
    import text_det
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, timeout=60)
    dur = float((r.stdout or "0").strip() or 0)
    if dur <= 6:
        return 0.0
    ts = [3.0 + (dur - 6.0) * i / max(1, samples - 1) for i in range(samples)]
    got = sf.grab_times(path, ts)
    if not got:
        return 0.0
    hits = 0
    for _t, fr in got:
        h = fr.shape[0]
        hits += bool(text_det.has_overlay_text(np.ascontiguousarray(fr[int(h * 0.70):]))[0])
    return hits / len(got)


def subtitled(path: Path) -> tuple[bool, str]:
    f = subtitle_frac(path)
    return f > SUB_MAX_FRAC, f"burned-in subtitles on {f:.0%} of sampled frames"


def shots(path: Path) -> list[tuple[float, float]]:
    with tempfile.TemporaryDirectory() as td:
        subprocess.run([sys.executable, "-m", "scenedetect", "-q", "-i", str(path),
                        "detect-content", "--threshold", "27", "list-scenes", "-o", td],
                       capture_output=True, text=True, timeout=900)
        hits = sorted(Path(td).glob("*-Scenes.csv"))
        if not hits:
            return []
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
    info = {"shots": len(long_), "clean": len(clean_fps), "distinct": len(distinct), "reason": ""}
    if len(distinct) < min_distinct:
        info["reason"] = (f"only {len(distinct)} clean distinct shots (need {min_distinct}; "
                          f"{len(long_)} shots >= {MIN_SHOT_S}s, {len(clean_fps)} clean)")
    return info


def check(path: Path, min_distinct: int = MIN_DISTINCT) -> tuple[bool, dict]:
    import scene_filter as sf
    import similarity as sim
    subs, why = subtitled(path)
    if subs:
        return False, {"shots": 0, "clean": 0, "distinct": 0, "reason": why}
    spans = shots(path)
    mids = [round((s + e) / 2, 3) for s, e in spans if e - s >= MIN_SHOT_S]
    frames = {}
    for i in range(0, len(mids), 40):
        for t, fr in sf.grab_times(path, mids[i:i + 40]):
            frames[round(t, 3)] = fr
    info = evaluate(spans, frames, sf.detect_frame, sim.fingerprint_frame, sim.fingerprints_similar, min_distinct)
    return not info["reason"], info


if __name__ == "__main__":
    ok, info = check(Path(sys.argv[1]))
    print(("OK " if ok else "REJECT ") + str(info))
    raise SystemExit(0 if ok else 1)
