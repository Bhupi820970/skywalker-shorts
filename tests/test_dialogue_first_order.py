"""BiBi Dec 8 2026: dialogue scenes FIRST, then ONE 9-10 s flashback of the named lead at the END - never the old
song-only "action -> talk -> action" cut. Old-order renders that were never posted must not go out; games / sports
may stay song-only; posted videos are never touched."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import edit_mode as EM
import pipeline as P
import backup_stock as BS


def _shot(act, vis):
    return {"act": act, "visible": vis}


GOOD = [_shot(1, 6.0), _shot(1, 5.5), _shot(1, 7.0), _shot(2, 1.6), _shot(2, 2.0), _shot(2, 1.8), _shot(2, 2.2), _shot(2, 2.0)]


def test_good_order_passes():
    assert EM.edit_order_problems(GOOD, P.DLG_ACT2_MIN_S, P.DLG_ACT2_MAX_S) == []


@pytest.mark.parametrize("edl, why", [
    ([_shot(2, 3.0), _shot(1, 6.0), _shot(2, 7.0)], "opens on action"),
    ([_shot(1, 6.0), _shot(2, 4.0), _shot(1, 4.0), _shot(2, 5.6)], "comes back"),
    ([_shot(2, 9.6), _shot(2, 9.6)], "no dialogue"),
    ([_shot(1, 6.0), _shot(1, 8.0)], "no ending montage"),
    ([_shot(1, 12.0), _shot(2, 3.0), _shot(2, 3.0)], "ending montage 6.0s"),
    ([_shot(1, 12.0), _shot(2, 8.0), _shot(2, 6.0)], "ending montage 14.0s"),
])
def test_old_or_wrong_orders_are_rejected(edl, why):
    bad = EM.edit_order_problems(edl, P.DLG_ACT2_MIN_S, P.DLG_ACT2_MAX_S)
    assert bad and any(why in b for b in bad), bad


def test_flashback_is_9_to_10_seconds_and_lead_only():
    assert 7.0 <= P.DLG_ACT2_MIN_S < P.DLG_ACT2_TARGET_S < P.DLG_ACT2_MAX_S <= 11.0   # BiBi Dec 9: 7-11 s
    assert P.LEAD_TAIL_S >= P.DLG_ACT2_MAX_S          # the whole ending montage may be the named lead


def test_required_guard_stops_wrong_plans(monkeypatch):
    monkeypatch.setattr(P, "DIALOGUE_REQUIRED", True)
    P._require_dialogue_first(GOOD)
    with pytest.raises(SystemExit, match="dialogue-first edit required"):
        P._require_dialogue_first([_shot(2, 4.0), _shot(1, 6.0), _shot(2, 6.0)])
    monkeypatch.setattr(P, "DIALOGUE_REQUIRED", False)
    P._require_dialogue_first([_shot(2, 9.6)])         # games / sports: song-only stays allowed


def test_no_song_only_fallback_when_dialogue_first_required(monkeypatch):
    monkeypatch.delenv("SKY_ACT2_EXPAND", raising=False)
    monkeypatch.setattr(P, "DIALOGUE_STRICT", False)
    monkeypatch.setattr(P, "DIALOGUE_REQUIRED", True)
    with pytest.raises(SystemExit, match="dialogue-first"):
        P._no_second_clip(1, 2.0)
    with pytest.raises(SystemExit, match="dialogue-first edit required"):
        P._dialogue_fallback()


def test_failure_moves_to_next_clip_then_title():
    import title_swap
    for msg in ("dialogue-first edit required: no dialogue act (song-only / action-only edit)",
                "act 2 flashback needs another clip of this title (bundle has 1 clip(s), 2.0s from other clips): "
                "too short; dialogue-first edit required, not making the old song-only montage"):
        assert title_swap.should_try_next_source(msg) and title_swap.should_swap(msg)


def test_games_and_sports_may_stay_song_only():
    assert EM.song_only_allowed({"pillar": "gaming"})
    assert EM.song_only_allowed({"tags": ["GTA 6", "trailer"]})
    assert EM.song_only_allowed({"slug": "nba-finals", "tags": []})
    assert EM.song_only_allowed({}, "gta6")
    assert not EM.song_only_allowed({"pillar": "movie", "tags": ["john wick", "keanu reeves"]})
    assert not EM.song_only_allowed({"pillar": "anime", "slug": "vinlandsaga"})


def _res(mode=None, **kw):
    r = {"id": "x", "status": "done", "asset_url": "https://example.invalid/x.mp4", "at": "2026-12-08 09:00 IST",
         "title": "t", "hook": "h", "description": "d"}
    if mode:
        r["layout"] = {"edit_mode": mode}
    r.update(kw)
    return r


def test_unposted_old_order_render_never_publishes(monkeypatch):
    monkeypatch.delenv("SKY_DIALOGUE_EDIT", raising=False)
    old = _res("music_only")
    assert BS.is_old_edit(old) and not BS.is_ready_result(old)
    assert BS.is_old_edit(_res(None))                  # pre-Nov-19 renders had no edit_mode: all song-only
    for mode in ("two_act", "dialogue_drop"):
        assert not BS.is_old_edit(_res(mode))
    assert not BS.is_old_edit(_res("music_only", tags=["gta 6"]))


def test_posted_videos_are_history_and_untouched(monkeypatch):
    monkeypatch.delenv("SKY_DIALOGUE_EDIT", raising=False)
    assert not BS.is_old_edit(_res("music_only", buffer_post_id="abc"))
    assert not BS.is_old_edit(_res("music_only", youtube_url="https://youtu.be/x"))


def test_switch_off_restores_old_behaviour(monkeypatch):
    monkeypatch.setenv("SKY_DIALOGUE_EDIT", "0")
    assert not BS.is_old_edit(_res("music_only"))


def test_publishers_skip_old_order_renders():
    for f in ("scripts/buffer_post.py", "scripts/yt_upload.py", "scripts/plan.py"):
        assert "is_old_edit" in (ROOT / f).read_text(), f
