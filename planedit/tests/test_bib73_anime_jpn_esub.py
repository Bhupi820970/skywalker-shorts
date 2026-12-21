"""BiBi Dec 21: anime edits may use Japanese audio + English SOFT subtitles (ESUB) when no English-audio file exists.
English audio is still preferred, Hindi-only audio is never used, live-action plans still need English audio, and
burned-in (hardcoded) subtitle files stay rejected. Run: python3 -m unittest tests/test_bib73_anime_jpn_esub.py
(no network, no Telegram; a tiny local MKV is generated with ffmpeg for the render-side checks)."""
import asyncio, base64, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "userbot"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
import common  # noqa: E402

MB, GB = 1024 ** 2, 1024 ** 3
TITLE = "Crimson Blade Story"     # made-up title


def anime_plan(**kw):
    p = {"title": TITLE, "year": 2020, "content_type": "series", "kind": "anime", "season": 1, "episodes": [2],
         "scenes": [{"order": 1, "dialogue_start_text": "hello there"}]}
    p.update(kw); return p


def live_plan(**kw):
    p = anime_plan(kind="series"); p.update(kw); return p


def aud(idx, lang, title=""):
    return {"index": idx, "codec_type": "audio", "codec_name": "aac", "tags": {"language": lang, "title": title}}


def sub(idx, lang="eng", codec="subrip", title="", forced=0):
    return {"index": idx, "codec_type": "subtitle", "codec_name": codec, "tags": {"language": lang, "title": title},
            "disposition": {"forced": forced}}


VID = {"index": 0, "codec_type": "video", "codec_name": "h264"}


class AnimeDetection(unittest.TestCase):
    def test_anime_signals(self):
        self.assertTrue(common.is_anime({"kind": "anime"}))
        self.assertTrue(common.is_anime({"content_type": "Anime"}))
        self.assertTrue(common.is_anime({"category": "anime"}))
        self.assertTrue(common.is_anime({"kind": "series", "allow_jpn_esub": True}))
        self.assertFalse(common.is_anime({"kind": "movie", "content_type": "movie"}))
        self.assertFalse(common.is_anime({"kind": "series", "content_type": "series"}))
        self.assertFalse(common.is_anime(None))

    def test_track_rules(self):
        self.assertEqual(common.jpn_esub_tracks([VID, aud(1, "jpn"), sub(2)]), (1, 2))
        self.assertEqual(common.jpn_esub_tracks([VID, aud(1, "hin"), aud(2, "jpn"), sub(3)]), (2, 3))   # never Hindi
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "hin"), sub(2)]))                         # Hindi-only + ESUB
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "jpn")]))                                 # no subtitle
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "jpn"), sub(2, codec="hdmv_pgs_subtitle")]))   # picture subs
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "jpn"), sub(2, title="Signs & Songs")]))  # signs only
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "jpn"), sub(2, lang="spa")]))
        self.assertIsNone(common.jpn_esub_tracks([VID, aud(1, "jpn"), aud(2, "eng"), sub(3)]))        # English audio wins
        self.assertEqual(common.source_lang_mode([VID, aud(1, "jpn"), sub(2)], anime_plan()), "jpn_esub")
        self.assertEqual(common.source_lang_mode([VID, aud(1, "jpn"), sub(2)], live_plan()), "no")
        self.assertEqual(common.source_lang_mode([VID, aud(1, "eng")], live_plan()), "eng")


class UserbotPick(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import fetch
            from telethon import types
        except ImportError as e:      # telethon missing on this machine
            raise unittest.SkipTest(str(e))
        fetch.log = lambda *a, **k: None
        cls.F, cls.types = fetch, types

    def test_classify_lang(self):
        F = self.F
        ja = [VID, aud(1, "jpn"), sub(2)]
        self.assertEqual(F.classify_lang(ja, "x.mkv", allow_jpn_esub=False), "no")       # live-action: still rejected
        self.assertEqual(F.classify_lang(ja, "x.mkv", allow_jpn_esub=True), "jpn_esub")  # anime: accepted
        self.assertEqual(F.classify_lang([VID, aud(1, "hin"), sub(2)], "x ESub", allow_jpn_esub=True), "no")
        self.assertEqual(F.classify_lang([VID, aud(1, "hin"), aud(2, "jpn"), sub(3)], "", allow_jpn_esub=True), "jpn_esub")
        self.assertEqual(F.classify_lang([VID, aud(1, "jpn"), aud(2, "eng"), sub(3)], "", allow_jpn_esub=True), "eng")
        self.assertEqual(F.classify_lang([VID, aud(1, "jpn")], "", allow_jpn_esub=True), "no")
        # track list unreadable: only an anime file labelled Japanese + ESUB goes on (the render checks the real tracks)
        self.assertEqual(F.classify_lang([], "Show.S01E02.1080p.Japanese.ESub.mkv", allow_jpn_esub=True), "unk")
        self.assertEqual(F.classify_lang([], "Show.S01E02.1080p.Japanese.ESub.mkv", allow_jpn_esub=False), "no")
        self.assertEqual(F.classify_lang([], "Show.S01E02.1080p.Hindi.ESub.mkv", allow_jpn_esub=True), "no")

    def test_label_skip_and_hardsub(self):
        F = self.F
        self.assertFalse(F._label_lang_skip("Show S01E02 1080p Japanese ESub", anime_plan()))
        self.assertTrue(F._label_lang_skip("Show S01E02 1080p Japanese ESub", live_plan()))
        self.assertTrue(F._label_lang_skip("Show S01E02 1080p Hindi ESub", anime_plan()))
        self.assertFalse(F._label_lang_skip("Show S01E02 1080p Hindi English", anime_plan()))
        self.assertTrue(F.HS.filename_has_hardsub("Show.S01E02.1080p.Japanese.HardSub.mkv"))

    # ---- vault scan with a fake client: English first, Japanese + ESUB only as the fallback
    def _msgs(self, names):
        T = self.types

        class Doc:
            def __init__(self, name):
                self.mime_type = "video/x-matroska"; self.size = 900 * MB
                self.attributes = [T.DocumentAttributeFilename(file_name=name), T.DocumentAttributeVideo(duration=1440, w=1920, h=1080)]

        class Msg:
            def __init__(self, mid, name):
                self.id = mid; self.document = Doc(name); self.message = ""; self.media = None
        return [Msg(mid, n) for mid, n in names]

    def _vault(self, names, plan, langs):
        F = self.F
        msgs = self._msgs(names)

        class C:
            async def get_messages(self, vault, ids=None):
                return next((m for m in msgs if m.id == ids), None)

            async def iter_messages(self, vault, limit=None):
                for m in sorted(msgs, key=lambda m: -m.id):
                    yield m

        async def lang(c, m, allow_jpn_esub=False):
            v = langs[m.id]
            return ("no" if v == "jpn_esub" and not allow_jpn_esub else v)
        old = F._lang_check; F._lang_check = lang
        skip = os.environ.pop("SKIP_VAULT_IDS", None)
        try:
            return asyncio.run(F.from_vault(C(), "vault", plan, 2, {}))[0]
        finally:
            F._lang_check = old
            if skip is not None: os.environ["SKIP_VAULT_IDS"] = skip

    def test_vault_prefers_english_then_japanese_esub(self):
        jp = (10, "Crimson.Blade.Story.S01E02.1080p.Japanese.ESub.mkv")
        en = (5, "Crimson.Blade.Story.S01E02.1080p.English.mkv")
        langs = {10: "jpn_esub", 5: "eng"}
        self.assertEqual(self._vault([jp, en], anime_plan(), langs), 5)       # English audio still preferred
        self.assertEqual(self._vault([jp], anime_plan(), langs), 10)          # no English file: Japanese + ESUB used
        self.assertIsNone(self._vault([jp], live_plan(), langs))              # live-action: still English only

    def test_vault_never_hindi_only_or_hardsub(self):
        hi = (11, "Crimson.Blade.Story.S01E02.1080p.Hindi.ESub.mkv")
        hs = (12, "Crimson.Blade.Story.S01E02.1080p.Japanese.HardSub.mkv")
        self.assertIsNone(self._vault([hi, hs], anime_plan(), {11: "no", 12: "jpn_esub"}))


SRT = """1
00:00:01,000 --> 00:00:03,000
We fight together until the very end.

2
00:00:03,500 --> 00:00:05,500
No matter what happens, I will protect you.

3
00:00:06,000 --> 00:00:08,000
Then let us go, the storm is coming.

4
00:00:08,500 --> 00:00:10,500
Stay behind me and do not look back.

5
00:00:11,000 --> 00:00:13,000
This is where our story begins.

6
00:00:13,500 --> 00:00:15,500
I promised everyone we would return.
"""


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg missing")
class RenderJapaneseEsub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import numpy  # noqa: F401
            import render as R
            import build2 as B
        except ImportError as e:
            raise unittest.SkipTest(str(e))
        cls.R, cls.B = R, B
        cls.tmp = tempfile.mkdtemp()
        srt = os.path.join(cls.tmp, "s.srt")
        with open(srt, "w") as fh: fh.write(SRT)
        cls.src = os.path.join(cls.tmp, "ep.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24:duration=18",
                        "-f", "lavfi", "-i", "sine=f=300:d=18", "-f", "lavfi", "-i", "sine=f=500:d=18", "-i", srt,
                        "-map", "0", "-map", "1", "-map", "2", "-map", "3", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-c:s", "srt", "-metadata:s:a:0", "language=hin", "-metadata:s:a:1", "language=jpn",
                        "-metadata:s:s:0", "language=eng", cls.src], check=True, timeout=120)
        cls.info = cls.R.probe(cls.src)[0]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.R._AMAP_CACHE.pop(self.src, None); self.B.SUB_MODE.clear()

    def test_maps_japanese_not_hindi(self):
        R = self.R
        self.assertIsNone(R.jpn_esub_audio_map(self.src, self.info, live_plan()))
        self.assertEqual(R.jpn_esub_audio_map(self.src, self.info, anime_plan()), "0:2")    # stream 1 is Hindi
        self.assertEqual(R.eng_audio_map(self.src), "0:2")          # every later cut / vocals pass uses Japanese
        self.B.SUB_MODE[self.src] = "jpn_esub"
        self.assertEqual(self.B._alt_audio_maps(self.src, "0:2"), [])   # voice-check fallback never switches to Hindi

    def test_embedded_english_cues_only(self):
        with mock.patch.dict(sys.modules, {"opensubtitles": None}):
            L = self.R.get_subs(self.src, self.info, anime_plan(), "main", allow_whisper=False, embedded_stream=True, embedded_only=True)
        self.assertEqual(len(L), 6)
        self.assertEqual(self.R.SUB_ORIGIN[self.src], "embedded")
        self.assertAlmostEqual(L[1][0], 3.5, delta=0.05)

    def _no_english_whisper(self):
        def boom(*a, **k):
            raise AssertionError("English speech recognition must not judge Japanese audio")
        return [mock.patch.object(self.B, n, boom) for n in ("src_words", "words_of", "vwords", "forced_align", "transcript_match")]

    def test_match_and_captions_from_embedded_cues(self):
        B = self.B
        L = [(1.0, 3.0, "We fight together until the very end."), (3.5, 5.5, "No matter what happens, I will protect you."),
             (6.0, 8.0, "Then let us go, the storm is coming.")]
        ps = self._no_english_whisper()
        for p_ in ps: p_.start()
        try:
            m = B.esub_match_block(L, "we fight together until the very end", "no matter what happens i will protect you", 1.0, [0.2, 0.35], 30)
            self.assertTrue(m["verified"]); self.assertEqual(m["method"], "esub_subtitle")
            self.assertAlmostEqual(m["st"], 0.8, places=2); self.assertAlmostEqual(m["en"], 5.85, places=2)
            caps = B.esub_caps(L, m["st"], m["en"] - m["st"])
            words = [w for _a, _b, w in caps]
            self.assertEqual(words[0], "We"); self.assertEqual(words[-1], "you.")
            self.assertNotIn("storm", " ".join(words))                 # nothing outside the clip
            self.assertAlmostEqual(caps[0][0], 0.2, places=2)          # on the cue's own start (1.0 s in the source)
            self.assertTrue(all(0.0 <= a < b <= m["en"] - m["st"] + 1e-6 for a, b, _w in caps))
            bad = B.esub_match_block(L, "a line nobody ever says here", None, 1.0, [0.2, 0.35], 30)
            self.assertFalse(bad["verified"])
        finally:
            for p_ in ps: p_.stop()

    def test_build_uses_japanese_track_and_cues_without_noeng(self):
        B, R = self.B, self.R

        class Stop(Exception):
            pass
        seen = {}

        def stop(clips, srcs, infos):
            seen["clips"] = clips; raise Stop()

        def no_eng(*a, **k):
            raise R.NoEnglishAudioError("no English audio detected")
        plan = anime_plan(scenes=[{"order": 1, "dialogue_start_text": "We fight together until the very end",
                                   "dialogue_end_text": "No matter what happens, I will protect you", "approx_time": "00:00:01",
                                   "max_clip_sec": 30}], audio={}, effects=[], song={"catalog_id": "x"})
        ps = self._no_english_whisper() + [mock.patch.object(R, "verify_english_audio", no_eng),
                                           mock.patch.object(B, "check_and_fix_scene_cuts", stop),
                                           mock.patch.dict(sys.modules, {"opensubtitles": None})]
        if hasattr(B, "gemini_cut_qa"): ps.append(mock.patch.object(B, "gemini_cut_qa", lambda *a, **k: None))
        B.CACHE_IN.clear(); B.CACHE_OUT.clear()
        for p_ in ps: p_.start()
        try:
            with self.assertRaises(Stop):
                B.build({"main": self.src}, None, plan, {}, os.path.join(self.tmp, "out.mp4"))
        finally:
            for p_ in ps: p_.stop()
        self.assertEqual(B.QA["checks"]["audio"]["tracks"]["main"], "0:2")
        self.assertEqual(B.QA["checks"]["audio"]["jpn_esub"], ["main"])
        (_k, _s, m), = seen["clips"]
        self.assertEqual(m["method"], "esub_subtitle")
        self.assertAlmostEqual(float(m["st"]), 0.8, delta=0.05)   # container start offset of the test file
        self.assertNotIn("FAILED", [b.get("status") for b in B.QA["blocks"]])

    def test_live_action_still_noeng(self):
        B, R = self.B, self.R

        def no_eng(*a, **k):
            raise R.NoEnglishAudioError("no English audio detected")
        plan = live_plan(scenes=[{"order": 1, "dialogue_start_text": "We fight together until the very end",
                                  "dialogue_end_text": "", "approx_time": "00:00:01"}], audio={}, effects=[])
        with mock.patch.object(R, "verify_english_audio", no_eng):
            with self.assertRaises(R.NoEnglishAudioError):
                B.build({"main": self.src}, None, plan, {}, os.path.join(self.tmp, "out.mp4"))


if __name__ == "__main__":
    unittest.main()
