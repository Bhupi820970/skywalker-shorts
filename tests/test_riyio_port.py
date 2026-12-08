"""BiBi Dec 4: Skywalker Shorts made like riyio (conversations, scene flash + whoosh, lead-only ending,
typography captions, meme / ringtone songs never used, songs not repeated)."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pipeline as P          # noqa: E402
import sky_fx                 # noqa: E402
import song_quality as SQ     # noqa: E402
import music_lib              # noqa: E402


def test_one_sitting_is_never_split():
    lines = [{"a": 10.0, "vis": 2.0}, {"a": 12.3, "vis": 2.0}, {"a": 14.9, "vis": 1.8}, {"a": 17.0, "vis": 2.0}]
    assert [c["conv"] for c in P.split_convs(lines)] == [0, 0, 0, 0]


def test_two_real_conversations_and_a_lone_third_is_dropped():
    lines = [{"a": 10, "vis": 2}, {"a": 12.2, "vis": 2}, {"a": 40, "vis": 2}, {"a": 42, "vis": 1.5}, {"a": 80, "vis": 2}]
    out = P.split_convs(lines)
    assert [c["conv"] for c in out] == [0, 0, 1, 1]          # never invented, never re-ordered


def test_third_conversation_only_when_it_really_exists():
    lines = [{"a": 10, "vis": 2}, {"a": 40, "vis": 2}, {"a": 80, "vis": 2}, {"a": 82.1, "vis": 2}]
    assert [c["conv"] for c in P.split_convs(lines)] == [0, 1, 2, 2]


def test_flash_and_whoosh_only_into_the_next_conversation():
    edl = [{"act": 1, "conv": 0, "t0": 0.0, "t1": 3.0}, {"act": 1, "conv": 0, "t0": 3.0, "t1": 6.0},
           {"act": 1, "conv": 1, "t0": 6.0, "t1": 9.5}, {"act": 2, "t0": 9.5, "t1": 10.0}]
    assert P.conv_starts(edl) == [6.0]
    assert P.conv_prev_speech_end(edl, 6.0) == 6.0
    one = [{"act": 1, "conv": 0, "t0": 0.0, "t1": 5.0}, {"act": 2, "t0": 5.0, "t1": 6.0}]
    assert P.conv_starts(one) == []                           # one conversation: only the drop hit
    st = sky_fx.whoosh_starts([(6.0, 5.2), (12.0, 11.9)])
    assert st[0] == pytest.approx(6.0 - sky_fx.WHOOSH_LEAD_S) and st[1] == 11.9   # never over earlier words
    f = sky_fx.scene_flash_filter([6.0], 30)
    assert "eq(n,180)" in f and "white@" in f
    assert sky_fx.scene_flash_filter([], 30) == ""


def test_lead_tail_constant():
    # BiBi Dec 8 2026: the closing flashback of the named lead runs 9-10 s, so the whole of it is lead-only
    assert 9.0 <= P.DLG_ACT2_MIN_S < P.DLG_ACT2_TARGET_S < P.DLG_ACT2_MAX_S <= P.LEAD_TAIL_S <= 10.5


def test_lead_shots_parsed_from_gemini():
    import sky_ai
    src = (ROOT / "sky_ai.py").read_text()
    assert '"lead_shots"' in src and "ONLY that lead is on screen" in src
    assert "never split one sitting into two" in src


def test_meme_and_ringtone_titles_never_offered():
    for t in ({"title": "GOOFY AHH BEAT", "artist": "x"}, {"title": "iPhone ringtone remix", "artist": "y"},
              {"title": "Vine Boom sound effect", "artist": "z"}):
        assert SQ.meme_title(t) and music_lib.is_denied_track(t)
    assert not SQ.meme_title({"title": "METAMORPHOSIS", "artist": "INTERWORLD"})


def test_ringtone_audio_detected():
    sr = 22050
    tt = np.arange(int(sr * 8)) / sr
    beep = (0.5 * np.sin(2 * np.pi * 5300 * tt) * (np.sin(2 * np.pi * 2 * tt) > 0)).astype(np.float32)
    rng = np.random.default_rng(1)
    song = (0.2 * np.sin(2 * np.pi * 110 * tt) + 0.1 * np.sin(2 * np.pi * 440 * tt)
            + 0.02 * rng.standard_normal(len(tt))).astype(np.float32)
    assert SQ.ringtone_score(beep, sr) > SQ.RINGTONE_MAX
    assert SQ.ringtone_score(song, sr) <= SQ.RINGTONE_MAX


def test_songs_do_not_repeat_for_two_weeks(tmp_path):
    from datetime import datetime, timedelta, timezone
    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 4, 12, tzinfo=ist)
    (tmp_path / "a.json").write_text(json.dumps({"id": "a", "status": "done", "music": "song_a.mp3",
                                                 "at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M IST")}))
    assert music_lib.MUSIC_COOLDOWN_DAYS >= 14
    files = music_lib.recent_music_files(tmp_path, now=now)
    assert "song_a.mp3" in files


def test_ringtone_song_is_cached(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(SQ, "ringtone_like", lambda p, **k: (calls.append(p) or (True, 0.4)))
    monkeypatch.setattr(P, "REPO", tmp_path)
    tr = {"file": "x.mp3", "path": str(tmp_path / "x.mp3")}
    assert P._ringtone_song(tr) and P._ringtone_song(tr)
    assert len(calls) == 1
    assert json.loads((tmp_path / "config" / "song_tags.json").read_text())["x.mp3"]["ringtone"] is True
