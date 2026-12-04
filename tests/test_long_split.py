"""BiBi Dec 4: 30-40 min sources become 3-4 parts, each under 12 min, nothing dropped, never cropped."""
import importlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
CF = importlib.import_module("clip_fetch")


@pytest.mark.parametrize("mins,parts", [(5, 1), (11, 1), (30, 3), (35, 4), (40, 4)])
def test_parts_under_12_min_and_cover_everything(mins, parts):
    plan = CF.part_plan(mins * 60)
    assert len(plan) == parts
    assert all(ln < 12 * 60 for _, ln in plan)
    assert sum(ln for _, ln in plan) == pytest.approx(mins * 60, abs=0.01)
    assert plan[0][0] == 0 and all(abs(plan[i][0] + plan[i][1] - plan[i + 1][0]) < 0.01 for i in range(len(plan) - 1))


def test_long_sources_are_not_filtered_out():
    assert CF.LONG_MAX_S >= 40 * 60


def test_split_keeps_size_and_audio(tmp_path, monkeypatch):
    src = tmp_path / "x_scene1_h264.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=9",
                    "-f", "lavfi", "-i", "sine=d=9", "-c:v", "libx264", "-g", "30", "-c:a", "aac", "-shortest",
                    str(src)], check=True)
    monkeypatch.setattr(CF, "PART_MAX_S", 4.0)
    names = ["x_scene1_h264.mp4", "x_scene2_h264.mp4", "x_scene3_h264.mp4"]
    parts = CF.split_long(src, 9.0, names)
    assert [p.name for p in parts] == names
    for p in parts:
        m = CF.probe(p)
        assert (m["w"], m["h"]) == (320, 180)       # never cropped
        a = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                            "-of", "csv=p=0", str(p)], capture_output=True, text=True).stdout.strip()
        assert a
    assert sum(CF.probe(p)["dur"] for p in parts) == pytest.approx(9.0, abs=1.2)
