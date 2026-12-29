"""BiBi's own song list (Dec 9): only his songs are picked; old tracks stay in library.json as backup."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import music_lib  # noqa: E402


def _lib(tmp: Path, rows):
    (tmp / "music" / "lib").mkdir(parents=True)
    for r in rows:
        (tmp / "music" / "lib" / r["file"]).write_bytes(b"0" * 2000)
    (tmp / "music" / "library.json").write_text(json.dumps({"dir": "music/lib", "tracks": rows}))


OLD = [{"file": "old_phonk.mp3", "title": "Old Phonk", "artist": "X", "genre": "phonk", "cat": "action",
        "source": "youtube", "priority": "high"},
       {"file": "old_love.mp3", "title": "Old Love", "artist": "Y", "genre": "romantic", "cat": "love",
        "source": "youtube"}]
BIBI = [{"file": "bibi_funk.mp3", "title": "FUNK POWER (Slowed)", "artist": "SUKA.", "genre": "phonk",
         "cat": "action", "source": "youtube", "priority": "high", "bibi": True},
        {"file": "bibi_love.mp3", "title": "Apocalypse", "artist": "Cigarettes After Sex", "genre": "romantic",
         "cat": "love", "source": "youtube", "priority": "high", "bibi": True}]


class BiBiSongs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        _lib(self.tmp, OLD + BIBI)
        self.env = patch.dict(os.environ, {"SKY_MUSIC_SOURCE": "library", "SKY_MUSIC_GENRE": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_action_edit_gets_bibi_action_song_only(self):
        for i in range(8):
            t = music_lib.pick(self.tmp, "anime", seed=f"s{i}", salt=str(i))
            self.assertEqual(t["file"], "bibi_funk.mp3")

    def test_love_edit_gets_bibi_love_song(self):
        t = music_lib.pick(self.tmp, "romance", seed="x", text="love story romance")
        self.assertEqual(t["file"], "bibi_love.mp3")

    def test_gemini_cannot_pick_an_old_song(self):
        t = music_lib.pick(self.tmp, "anime", prefer="old_phonk.mp3")
        self.assertEqual(t["file"], "bibi_funk.mp3")

    def test_catalog_lists_only_bibi_songs(self):
        files = {r["file"] for r in music_lib.catalog(self.tmp, mood="action")}
        self.assertEqual(files, {"bibi_funk.mp3"})

    def test_switch_off_restores_old_songs(self):
        with patch.dict(os.environ, {"SKY_BIBI_SONGS_ONLY": "0"}):
            files = {r["file"] for r in music_lib.catalog(self.tmp, mood="action")}
        self.assertIn("old_phonk.mp3", files)
