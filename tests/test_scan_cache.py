import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scan_cache  # noqa: E402


def test_key_changes_with_bytes_and_crop(tmp_path, monkeypatch):
    monkeypatch.setenv("SKY_SCAN_CACHE", str(tmp_path / "c"))
    a = tmp_path / "a.mp4"; a.write_bytes(b"x" * 1000)
    k1 = scan_cache.make_key(a, crop=[1, 2, 3, 4], stabilize=True)
    assert k1 == scan_cache.make_key(a, crop=[1, 2, 3, 4], stabilize=True)
    assert k1 != scan_cache.make_key(a, crop=[1, 2, 3, 5], stabilize=True)
    assert k1 != scan_cache.make_key(a, crop=[1, 2, 3, 4], stabilize=False)
    a.write_bytes(b"x" * 999 + b"y")
    assert k1 != scan_cache.make_key(a, crop=[1, 2, 3, 4], stabilize=True)


def test_save_load_and_logo_apply(tmp_path, monkeypatch):
    monkeypatch.setenv("SKY_SCAN_CACHE", str(tmp_path / "c"))
    scan_cache.save("k1", scenes=[{"start": 1, "end": 2}])
    scan_cache.save("k1", logo={"ok": True, "hits": {"1.00-2.00": ["logo"]}})
    d = scan_cache.load("k1")
    assert d["scenes"] and d["logo"]["ok"] is True
    assert scan_cache.load("other") == {}
    sc = [{"start": 1, "end": 2, "score": 5}, {"start": 3, "end": 4, "score": 5}]
    scan_cache.apply_logo_hits(sc, d["logo"]["hits"])
    assert sc[0]["skip"] and sc[0]["score"] == 0 and not sc[1].get("skip")


def test_failed_logo_scan_never_cached_in_pipeline():
    src = (Path(__file__).resolve().parents[1] / "pipeline.py").read_text()
    assert 'lres.get("ok") is True' in src and '_lc.get("ok") is True' in src
