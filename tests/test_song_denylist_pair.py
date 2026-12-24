"""One copyright-blocked song stays out of every song list and every picker."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import music_lib
import tg_songs


def setup_function(_fn):
    # other tests may point the cached denylist at a temp folder
    music_lib._DENY_CACHE = None
    music_lib._BLOCK_CACHE = None

BANNED_FILE = "bibi_criminal_britney_spears.mp3"


def test_banned_track_is_denied_in_every_form():
    for t in (
        {"file": BANNED_FILE, "title": "Criminal", "artist": "Britney Spears"},
        {"file": "renamed.mp3", "title": "Criminal (Slowed)", "artist": "Britney Spears"},
        {"file": "x.mp3", "title": "Criminal sped up", "artist": "Britney Spears"},
        {"file": "x.mp3", "credit": "Song: Britney Spears - Criminal"},
        {"file": "x.mp3", "title": "song", "source_url": "https://www.youtube.com/watch?v=7WvJFe_cRjI",
         "artist": "Britney Spears", "credit": "Criminal"},
    ):
        assert music_lib.is_denied_track(t, ROOT), t


def test_other_song_with_criminal_in_title_is_not_denied():
    assert not music_lib.is_denied_track({
        "file": "sw_funkcriminalslowed.mp3", "title": "FUNK CRIMINAL SLOWED", "artist": "ICEDMANE, DYSMAN",
        "source_id": "funk-criminal-slowed", "source_file": "FUNK CRIMINAL - SLOWED.mp3",
    }, ROOT)


def test_banned_track_is_not_in_any_song_list():
    lib = json.loads((ROOT / "music" / "library.json").read_text())
    assert all(t.get("file") != BANNED_FILE for t in lib["tracks"])
    assert all(not music_lib.is_denied_track(t, ROOT) or not t.get("bibi") for t in lib["tracks"])
    for p in ("config/bibi_songs.json", "config/priority_music.json", "music/credits.json"):
        fp = ROOT / p
        if fp.exists():
            blob = fp.read_text().lower()
            assert "britney" not in blob and BANNED_FILE not in blob, p
    deny = json.loads((ROOT / "config" / "music_denylist.json").read_text())
    assert any(e.get("file") == BANNED_FILE for e in deny["entries"])
    assert all(t.get("file") != BANNED_FILE for t in music_lib.catalog(ROOT))


class _M:
    def __init__(self, caption, name="", dur=200):
        self.message = caption
        self.file = type("F", (), {"name": name, "duration": dur})()
        self.document = None


def test_telegram_picker_never_offers_the_banned_song():
    msgs = [_M("Britney Spears Criminal", "Phonk__Britney_Spears_Criminal.mp3"),
            _M("Criminal slowed", "Britney Spears - Criminal (Slowed).mp3"),
            _M("FUNK CRIMINAL SLOWED", "sw_funkcriminalslowed.mp3"),
            _M("Velas Negras")]
    kept = [m.message for m in tg_songs.allowed(msgs)]
    assert kept == ["FUNK CRIMINAL SLOWED", "Velas Negras"]


def test_plan_naming_the_banned_song_gets_a_different_allowed_song():
    for asked in ("Britney Spears - Criminal", "Britney Spears Criminal", "m44 Britney Spears Criminal"):
        assert tg_songs.is_banned(asked), asked
    assert not tg_songs.is_banned("FUNK CRIMINAL SLOWED")
    # the mood fallback (dark villain) picks an allowed hard-beat song, never the banned one
    pool = tg_songs.allowed([_M("Britney Spears Criminal"), _M("Velas Negras"), _M("Snowfall")])
    caps = [m.message for m in pool]
    i = tg_songs.fallback_index(caps, "smooth villain dark")
    assert i is not None and caps[i] == "Velas Negras"


def test_plan_render_local_fallbacks_skip_banned_files():
    src = (ROOT / "planedit" / "scripts" / "render.py").read_text()
    assert "def song_file_banned" in src
    assert src.count("song_file_banned(f)") >= 2
    assert "R.song_file_banned(f)" in (ROOT / "planedit" / "scripts" / "build2.py").read_text()
