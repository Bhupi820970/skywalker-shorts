"""BiBi Dec 4: demo-v18 (Dark Knight, quarantined clips) auto-swapped to a Top Gun trailer and came out song-only.
A demo keeps its own scenes, and a dialogue demo never silently becomes a song-only montage."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_demo_never_title_swaps():
    src = (ROOT / "scripts" / "render_item.py").read_text()
    for fn in ("def _try_title_swap(", "def _try_backup("):
        body = src.split(fn, 1)[1].split("\ndef ", 1)[0]
        assert 'if item.get("demo"):' in body and "return False" in body


def test_dialogue_demo_has_no_song_only_fallback():
    src = (ROOT / "pipeline.py").read_text()
    body = src.split("def _dialogue_fallback(", 1)[1].split("\ndef ", 1)[0]
    assert "if DIALOGUE_STRICT:" in body and "raise SystemExit" in body
    assert 'DIALOGUE_STRICT = bool(DIALOGUE_EDIT and _ib.get("demo") and _ib.get("dialogue_edit"))' in src
