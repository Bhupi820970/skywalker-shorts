import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import queue_repair as QR  # noqa: E402
import footage_refill as FR  # noqa: E402


def _setup(tmp, monkeypatch, pool):
    (tmp / "queue").mkdir()
    (tmp / "results").mkdir()
    monkeypatch.setattr(QR.title_swap, "_load_pool", lambda root: pool)
    monkeypatch.setattr(QR.title_swap, "recently_used_slugs", lambda root: set())
    monkeypatch.setattr(QR.title_swap, "item_format", lambda it, root=None: "action")


def _item(iid, slug):
    return {"id": iid, "slug": slug, "status": "queued", "words": slug, "hook": slug,
            "sources": [f"https://x/releases/download/sources/{slug}_scene1_h264.mp4"]}


def test_swaps_starving_far_item_only(tmp_path, monkeypatch):
    pool = [_item("p1", "fresha"), _item("p2", "freshb")]
    _setup(tmp_path, monkeypatch, pool)
    now = datetime(2026, 12, 2, 8, 0, tzinfo=FR.IST)
    q = [_item("20261202-0900-soonstale", "soonstale"),      # < 6 h: may be rendering, untouched
         _item("20261202-1830-stale", "stale"),              # starving, far: swapped
         _item("20261202-2030-ok", "okslug"),                # has clips: untouched
         _item("20261202-2230-done", "donestale")]           # has a result file: untouched
    (tmp_path / "queue" / "2026-12-02.json").write_text(json.dumps(q))
    (tmp_path / "results" / "20261202-2230-done.json").write_text("{}")
    inv = {"fresha": 3, "freshb": 2, "okslug": 2}
    ch = QR.repair(tmp_path, inv, days=1, now=now)
    out = json.loads((tmp_path / "queue" / "2026-12-02.json").read_text())
    assert [c["id"] for c in ch] == ["20261202-1830-stale"]
    assert ch[0]["to"] in {"fresha", "freshb"}
    assert out[1]["id"] == "20261202-1830-stale" and out[1]["swapped_from"] == "stale"
    assert out[0]["slug"] == "soonstale" and out[2]["slug"] == "okslug" and out[3]["slug"] == "donestale"


def test_never_double_books_a_topic(tmp_path, monkeypatch):
    pool = [_item("p1", "onlyfresh")]
    _setup(tmp_path, monkeypatch, pool)
    now = datetime(2026, 12, 2, 0, 0, tzinfo=FR.IST)
    q = [_item("20261202-1600-a", "a"), _item("20261202-2030-b", "b")]
    (tmp_path / "queue" / "2026-12-02.json").write_text(json.dumps(q))
    ch = QR.repair(tmp_path, {"onlyfresh": 2}, days=1, now=now)
    assert [c["to"] for c in ch] == ["onlyfresh", None]


def test_no_candidate_leaves_item(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, [])
    now = datetime(2026, 12, 2, 0, 0, tzinfo=FR.IST)
    q = [_item("20261202-1600-a", "a")]
    (tmp_path / "queue" / "2026-12-02.json").write_text(json.dumps(q))
    ch = QR.repair(tmp_path, {}, days=1, now=now)
    assert ch[0]["to"] is None
    assert json.loads((tmp_path / "queue" / "2026-12-02.json").read_text())[0]["slug"] == "a"
