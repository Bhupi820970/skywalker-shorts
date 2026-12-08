import json
import title_swap


def _res(root, rid, attempts):
    (root / "results").mkdir(exist_ok=True)
    (root / "results" / f"{rid}.json").write_text(json.dumps({"id": rid, "at": "2026-12-08 10:00", "source_attempts": attempts}))


def test_repeat_logo_clip_blocked_for_good(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "release_asset_blocklist.json").write_text('{"note": "x", "assets": {"old_scene1_h264.mp4": "hand"}}')
    src = "https://github.com/o/r/releases/download/sources/"
    _res(tmp_path, "a", [{"source": src + "foo_scene1_h264.mp4", "error": "logo detected top-right"}])
    _res(tmp_path, "b", [{"source": src + "foo_scene1_h264.mp4", "error": "watermark in corner"},
                         {"source": src + "bar_scene2_h264.mp4", "error": "only 5 unique clean shots"}])
    _res(tmp_path, "c", [{"source": src + "baz_scene1_h264.mp4", "error": "logo"}, {"source": src + "baz_scene1_h264.mp4", "ok": True}])
    _res(tmp_path, "demo-x", [{"source": src + "qux_scene1_h264.mp4", "error": "logo"}] * 3)
    added = title_swap.persist_logo_quarantine(tmp_path)
    assert added == ["foo_scene1_h264.mp4"]
    assets = json.loads((tmp_path / "config" / "release_asset_blocklist.json").read_text())["assets"]
    assert "old_scene1_h264.mp4" in assets and "foo_scene1_h264.mp4" in assets
    assert title_swap.persist_logo_quarantine(tmp_path) == []
