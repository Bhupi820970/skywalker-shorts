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


def test_act1_takes_whole_conversations_not_scattered_lines():
    import sys
    sys.path.insert(0, str(ROOT))
    import sys; sys.path.insert(0, str(ROOT)); import pipeline as P
    # 3 sittings: A (0-20s, 5 lines), B (100-110s, 2 short lines), C (200-214s, 4 lines)
    mk = lambda i, a, vis=3.0, w=8: {"id": i, "a": a, "vis": vis, "words": w, "complete": True, "scene": 0}
    cands = [mk(0, 0), mk(1, 4), mk(2, 8), mk(3, 12), mk(4, 16), mk(5, 100, 1.5, 3), mk(6, 103, 1.5, 3),
             mk(7, 200), mk(8, 204), mk(9, 208), mk(10, 211)]
    q = lambda c: c["words"] * 0.25 + (2 if c["complete"] else 0)
    order = P.conversation_order(cands, q)
    ids = [c["id"] for c in order]
    assert ids == [0, 1, 2, 3, 4, 7, 8, 9, 10]          # best sitting first, in source order; weak B never used
    labelled = P.split_convs(sorted(order, key=lambda c: c["a"]))
    assert len(labelled) == len(order)                    # nothing picked is thrown away later


def test_one_conversation_is_consecutive_lines_of_one_sitting():
    import sys; sys.path.insert(0, str(ROOT)); import pipeline as P
    def L(a, vis, words=6, complete=True):
        return {"a": a, "vis": vis, "start": a, "end": a + vis, "words": words, "complete": complete, "scene": 0}
    cands = [L(5, 2.0), L(40, 2.5), L(43.0, 2.5), L(46.0, 3.0), L(49.5, 2.5), L(52.6, 3.0), L(90, 3.0, 12)]
    got = P.one_conversation(cands, lambda c: c["words"] * 0.25 + 2, [], want=12.0, cap=16.0)
    starts = [c["a"] for c in got]
    assert starts == [40, 43.0, 46.0, 49.5, 52.6], starts
    assert all(c["conv"] == 0 for c in got)
    # short pauses are kept so the talk breathes: each line runs up to the next one
    assert abs(got[0]["vis"] - 3.0) < 1e-6 and abs(got[2]["vis"] - 3.5) < 1e-6


if __name__ == "__main__":
    test_one_conversation_is_consecutive_lines_of_one_sitting()
