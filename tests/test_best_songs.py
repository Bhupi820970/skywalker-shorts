"""BiBi Dec 8 2026: "song bhi best to best" - popular real edit songs (his priority songs, trending YouTube edit
songs, real label releases), never archive.org / CC filler, meme or ringtone sounds; no repeat inside the cool-down."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import music_lib
from test_music_priority import T, _lib

TRACKS = [
    T("cc_phonk.mp3", "action", source="archive.org"), T("cc_phonk2.mp3", "action", source="archive.org"),
    T("yt_hit.mp3", "action", source="youtube", safety="claim_risk", title="Murder In My Mind", artist="Kordhell"),
    T("label.mp3", "action", safety="claim_risk", title="METAMORPHOSIS", artist="INTERWORLD"),
    T("ring.mp3", "action", source="youtube", safety="claim_risk", title="Nokia Ringtone Phonk Remix"),
    T("prio.mp3", "action", True),
]


def test_best_song_rule():
    by = {t["file"]: t for t in TRACKS}
    assert music_lib.is_best_song(by["yt_hit.mp3"]) and music_lib.is_best_song(by["label.mp3"])
    assert music_lib.is_best_song(by["prio.mp3"])
    assert not music_lib.is_best_song(by["cc_phonk.mp3"])
    assert not music_lib.is_best_song(by["ring.mp3"])


def test_pick_uses_only_best_songs(tmp_path, monkeypatch):
    monkeypatch.delenv("SKY_MUSIC_GENRE", raising=False)
    monkeypatch.delenv("SKY_BEST_SONGS", raising=False)
    monkeypatch.setattr(music_lib.perf, "load_perf", lambda AE: {})
    AE = _lib(tmp_path, TRACKS)
    got = {music_lib.pick(AE, "movie", f"s{i}", exclude=["prio.mp3"])["file"] for i in range(30)}
    assert got <= {"yt_hit.mp3", "label.mp3"} and got
    assert {r["file"] for r in music_lib.catalog(AE, mood="action")} <= {"yt_hit.mp3", "label.mp3", "prio.mp3"}


def test_all_best_on_cooldown_takes_a_fresh_song_not_a_repeat(tmp_path, monkeypatch):
    monkeypatch.delenv("SKY_MUSIC_GENRE", raising=False)
    monkeypatch.setattr(music_lib.perf, "load_perf", lambda AE: {})
    AE = _lib(tmp_path, TRACKS)
    t = music_lib.pick(AE, "movie", "s", exclude=["prio.mp3", "yt_hit.mp3", "label.mp3"])
    assert t["file"] in ("cc_phonk.mp3", "cc_phonk2.mp3")


def test_real_library_best_pools_are_real_songs():
    lib = json.loads((ROOT / "music" / "library.json").read_text())["tracks"]
    for mood in ("action", "love"):
        pool = music_lib.curated_tracks(lib, mood=mood)
        assert pool and all(music_lib.is_best_song(t) for t in pool), mood
        assert not any((t.get("source") or "") == "archive.org" for t in pool)
