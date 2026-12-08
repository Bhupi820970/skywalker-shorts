import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_shots_raises_when_detector_missing(monkeypatch, tmp_path):
    import subprocess
    import scene_precheck as sp

    class R:
        returncode, stdout, stderr = 1, "", "No module named scenedetect"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: R())
    with pytest.raises(RuntimeError):
        sp.shots(tmp_path / "x.mp4")


def test_box_service_self_heals_deps():
    src = (ROOT / "scripts" / "box_service.py").read_text()
    assert "def ensure_deps" in src and '"scenedetect"' in src
    assert "if ensure_deps():" in src


def test_precheck_crash_rejects_clip():
    src = (ROOT / "scripts" / "clip_fetch.py").read_text()
    assert 'good, sinfo = False, {"reason": f"precheck error' in src


def test_quarantined_clips_are_not_fresh():
    src = (ROOT / "scripts" / "clip_fetch.py").read_text()
    assert "title_swap.release_asset_blocklist(REPO)" in src
    sys.path.insert(0, str(ROOT / "scripts"))
    import clip_fetch
    have = {"jjk_scene1_h264.mp4", "jjk_scene2_h264.mp4"}
    assert clip_fetch.fresh_scene_count("jjk", have, {"jjk_scene1_h264.mp4"}) == 1
