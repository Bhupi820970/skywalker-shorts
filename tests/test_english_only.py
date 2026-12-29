import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import english_only as e

def test_drops_indian():
    assert e.is_non_english({"slug": "rrr", "pillar": "south"})
    assert e.is_non_english({"slug": "x", "pillar": "hollywood", "market": "IN"})
    assert e.is_non_english({"slug": "jawan", "tags": ["srk", "bollywood"]})
    assert e.is_non_english({"slug": "x", "dialogue_lang": "hi"})

def test_keeps_english():
    assert not e.is_non_english({"slug": "arcane", "pillar": "anime", "market": "US/UK", "tags": ["jinx", "arcane"]})
    assert not e.is_non_english({"slug": "batman", "pillar": "hollywood", "words": "THE BATMAN", "official_channels": ["Warner Bros."]})
    assert len(e.keep_english([{"slug": "a"}, {"pillar": "bollywood"}])) == 1

def test_wired():
    root = Path(__file__).resolve().parent.parent / "scripts"
    for f in ("fill_queue.py", "footage_refill.py", "clip_requests.py", "backup_stock.py"):
        assert "english_only" in (root / f).read_text(), f
