import os
import subprocess
import sys
import time

import clip_claims as cc


def _use(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "DIR", tmp_path)
    monkeypatch.setattr(cc, "FILE", tmp_path / "clip_claims.json")
    monkeypatch.setattr(cc, "LOCK", tmp_path / "clip_claims.lock")


def _other_pid():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    return p


def test_video_taken_by_live_other_downloader_is_skipped(tmp_path, monkeypatch):
    _use(tmp_path, monkeypatch)
    p = _other_pid()
    try:
        with cc._state() as d:
            d["videos"]["yt:abc"] = {"pid": p.pid, "t": time.time()}
        assert cc.claim_video("yt:abc") is False
    finally:
        p.kill(); p.wait()
    assert cc.claim_video("yt:abc") is True   # owner died -> free again


def test_finished_video_never_fetched_again(tmp_path, monkeypatch):
    _use(tmp_path, monkeypatch)
    assert cc.claim_video("yt:x1")
    cc.finish_video("yt:x1")
    assert cc.claim_video("yt:x1") is False


def test_scene_numbers_never_collide(tmp_path, monkeypatch):
    _use(tmp_path, monkeypatch)
    p = _other_pid()
    try:
        with cc._state() as d:
            d["names"]["ponyo_scene2_h264.mp4"] = {"pid": p.pid, "t": time.time()}
        have = {"ponyo_scene1_h264.mp4"}
        assert cc.reserve_name("ponyo", have, "ponyo_scene2_h264.mp4") == "ponyo_scene3_h264.mp4"
        n = cc.reserve_name("ponyo", have, "")
        assert n == "ponyo_scene3_h264.mp4"  # own reservation is reusable by self
        cc.name_uploaded("ponyo_scene3_h264.mp4", [1, 2, 3, 4])
        assert "ponyo_scene3_h264.mp4" in cc.shared_fingerprints()["clips"]
    finally:
        p.kill(); p.wait()
    # uploaded names stay taken even after the uploader exits
    with cc._state() as d:
        d["names"]["ponyo_scene3_h264.mp4"]["pid"] = 999999
    assert cc.reserve_name("ponyo", {"ponyo_scene1_h264.mp4"}, "ponyo_scene3_h264.mp4") == "ponyo_scene2_h264.mp4"
