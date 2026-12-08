import numpy as np

import clip_dupes
import scene_precheck as sp


def _frame(top=0, side=0, h=180, w=320, val=120):
    f = np.zeros((h, w, 3), np.uint8)
    f[top:h - top, side:w - side] = val
    return f


def test_clean_and_letterbox_ok():
    assert sp.bar_reason([_frame() for _ in range(20)]) == ""
    assert sp.bar_reason([_frame(top=20) for _ in range(20)]) == ""  # steady letterbox: render strips it


def test_side_bars_rejected():
    assert "side bars" in sp.bar_reason([_frame(side=30) for _ in range(20)])


def test_changing_bars_rejected():
    fr = [_frame(top=0) for _ in range(10)] + [_frame(top=30) for _ in range(10)]
    assert "change size" in sp.bar_reason(fr)


def test_dark_frames_ignored():
    assert sp.bar_reason([_frame(side=30, val=20) for _ in range(20)]) == ""


def test_duplicate_scene_found_and_not_false():
    rng = np.random.default_rng(1)
    old = [int(x) for x in rng.integers(0, 2**62, 10)]
    other = [int(x) for x in rng.integers(0, 2**62, 10)]
    db = {"clips": {}}
    clip_dupes.record(db, "darkknight_scene1_h264.mp4", old)
    near = [h ^ 0b101 for h in old[:6]] + other[:4]
    assert clip_dupes.find_duplicate(near, db) == "darkknight_scene1_h264.mp4"
    assert clip_dupes.find_duplicate(other, db) == ""
    assert clip_dupes.find_duplicate(old[:3], db) == ""  # too few shots to judge
