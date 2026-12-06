import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup_stock as b


def test_cooling_skips_topic_with_three_recent_fails():
    now = datetime(2026, 12, 5, 15, 0, tzinfo=b.IST)
    man = {"items": [
        {"id": "stock-dune-11", "status": "failed", "queued_at": "2026-12-04 00:33 IST"},
        {"id": "stock-dune-12", "status": "failed", "queued_at": "2026-12-04 06:53 IST"},
        {"id": "stock-dune-13", "status": "failed", "queued_at": "2026-12-05 02:40 IST"},
        {"id": "stock-arcane-01", "status": "failed", "queued_at": "2026-12-04 00:33 IST"},
        {"id": "stock-arcane-02", "status": "ready", "queued_at": "2026-12-04 06:53 IST"},
        {"id": "stock-arcane-03", "status": "failed", "queued_at": "2026-12-05 02:40 IST"},
        {"id": "stock-jjk-01", "status": "failed", "queued_at": "2026-11-20 00:33 IST"},
        {"id": "stock-jjk-02", "status": "failed", "queued_at": "2026-11-20 06:53 IST"},
        {"id": "stock-jjk-03", "status": "failed", "queued_at": "2026-11-21 02:40 IST"},
    ]}
    assert b.cooling_slugs(man, now) == {"dune"}


def test_auto_qc_ignores_intro_text_only():
    import importlib
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    aq = importlib.import_module("auto_qc")
    src = Path(aq.__file__).read_text()
    assert "float(t) < cover_end" in src


def test_english_only_pool_and_cover_window():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import title_swap, auto_qc
    assert not title_swap.english_title({"pillar": "bollywood", "market": "IN"})
    assert not title_swap.english_title({"pillar": "south", "market": "IN"})
    assert title_swap.english_title({"pillar": "anime", "market": "US/UK"})
    slugs = {title_swap.title_slug(c) for c in title_swap._load_pool()}
    assert "omshantiom" not in slugs
    assert 0.06 < auto_qc.cover_window(Path("/nope.mp4"), {"cover_hold_s": 0.0667}) <= auto_qc.INTRO_TEXT_GRACE_S
    assert auto_qc.cover_window(Path("/nope.mp4"), {}) == 0.0
