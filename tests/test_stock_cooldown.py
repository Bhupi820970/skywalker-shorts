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
    assert aq.INTRO_TEXT_GRACE_S == 0.5
    src = Path(aq.__file__).read_text()
    assert 'float(t) < INTRO_TEXT_GRACE_S' in src and 'r != "text_overlay"' in src
