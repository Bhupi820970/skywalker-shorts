import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))
import plan  # noqa: E402


def test_twin_after_slot_and_never_busy_movie(monkeypatch):
    import backup_stock as bs
    seen = {}

    def fake(limit=None, twin=False, exclude_slugs=None, **k):
        seen["ex"] = set(exclude_slugs or ())
        seen["twin"] = twin
        return [x for x in ["stock-arcane-08", "stock-dune-03"] if x.split("-")[1] not in seen["ex"]][:limit]

    monkeypatch.setattr(bs, "next_refill_ids", fake)
    items = {"20261206-1830-mashle": {"slug": "mashle"}}
    out = plan.add_twins(["20261206-1830-mashle"], items, {"stock-arcane-07"}, 4)
    assert seen["twin"] is True and {"mashle", "arcane"} <= seen["ex"]
    assert out == ["20261206-1830-mashle", "stock-dune-03"]


def test_no_twin_without_room():
    items = {"a": {"slug": "x"}}
    assert plan.add_twins(["a", "b", "c", "d"], items, set(), 4) == ["a", "b", "c", "d"]
