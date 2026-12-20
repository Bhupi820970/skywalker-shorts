"""BiBi Dec 21: 4-layer subtitles (embedded -> OpenSubtitles keys -> free public .srt -> speech-recognition cues
for the AI) and the post-cut Gemini check of every dialogue clip.
Run: python3 -m pytest -q tests/test_subtitle_layers.py   (no network; the live check runs only with LIVE_SUBS_TITLE set)."""
import gzip, io, json, os, sys, tempfile, unittest, zipfile, base64

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "a" * 44)
import ai_scene_finder as A  # noqa: E402
import build2 as B  # noqa: E402
import opensubtitles as OS  # noqa: E402
import public_subs as PS  # noqa: E402
import render as R  # noqa: E402

for mod in (A, B, PS):
    mod.log = lambda *a, **k: None
B.note = lambda *a, **k: None
OS._log = lambda *a, **k: None

LINES = ["What do you want from me?", "I told you to wait in the car.", "You never listen, do you?",
         "Is that the plan or is it a guess?", "It is what it is, and you know it."]


def srt_text(n=120, ad=True):
    out = []
    if ad:
        out.append("1\n00:00:05,000 --> 00:00:09,000\nDownloaded from www.example-subs.test\n")
    for i in range(n):
        a = 60 + i * 6
        out.append(f"{i + 2}\n00:{a // 60:02d}:{a % 60:02d},250 --> 00:{(a + 3) // 60:02d}:{(a + 3) % 60:02d},750\n{LINES[i % 5]}\n")
    return "\n".join(out)


class OpenSubtitlesKeys(unittest.TestCase):
    def setUp(self):
        OS._DEAD.clear()
        self.saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("OPENSUBTITLES_API_KEY")}
        os.environ.update({"OPENSUBTITLES_API_KEY": "k1", "OPENSUBTITLES_API_KEY_2": "k2"})
        self._req, self._fetch = OS._req, OS._fetch

    def tearDown(self):
        OS._req, OS._fetch = self._req, self._fetch
        for k in [k for k in os.environ if k.startswith("OPENSUBTITLES_API_KEY")]: os.environ.pop(k)
        os.environ.update(self.saved)

    def test_key_names(self):
        os.environ["OPENSUBTITLES_API_KEY_5"] = "k5"
        self.assertEqual(OS.keys(), ["k1", "k2", "k5"])

    def test_429_on_key_1_rotates_to_key_2(self):
        used = []
        def req(url, key, data=None, timeout=25):
            used.append(key)
            if key == "k1": raise OS._Quota()
            if "download" in url: return {"link": "https://dl.opensubtitles.com/x.srt", "remaining": 5}
            return {"data": [{"attributes": {"language": "en", "files": [{"file_id": 7}], "feature_details": {"year": 2001}}}]}
        OS._req = req
        OS._fetch = lambda link, timeout=40: srt_text(ad=False).encode()
        L = OS.fetch_subs({"title": "Some Film", "year": 2001})
        self.assertEqual(len(L), 120)
        self.assertEqual(used[0], "k1"); self.assertIn("k2", used)
        self.assertIn("k1", OS._DEAD)

    def test_workflow_passes_both_keys(self):
        y = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        for n in ("OPENSUBTITLES_API_KEY", "OPENSUBTITLES_API_KEY_2"):
            self.assertIn(n + ": " + chr(36) + "{{ secrets." + n + " }}", y)


class PublicSrt(unittest.TestCase):
    def fake_get(self, routes):
        def get(url, headers=None, timeout=30):
            for k, v in routes.items():
                if k in url: return v if isinstance(v, bytes) else v.encode()
            raise ValueError("404")
        return get

    def test_parse_validate_and_strip_ads(self):
        cues = PS.clean_and_check(PS.parse(srt_text()))
        self.assertEqual(len(cues), 120)
        self.assertFalse([c for c in cues if "www." in c[2]])
        self.assertEqual(PS.clean_and_check(PS.parse(srt_text(n=30))), [])               # too few lines
        foreign = srt_text()
        for en_, es_ in zip(LINES, ["Que quieres de mi?", "Te dije que esperaras en el coche.", "Nunca escuchas, verdad?",
                                    "Es ese el plan o es una idea?", "Es lo que hay, y lo sabes."]):
            foreign = foreign.replace(en_, es_)
        self.assertEqual(PS.clean_and_check(PS.parse(foreign)), [])                       # not English

    def test_id_then_rest_mirror_then_yify(self):
        sug = json.dumps({"d": [{"id": "tt0000001", "l": "Some Film", "y": 2001, "qid": "movie"},
                                {"id": "tt0000002", "l": "Some Film", "y": 2019, "qid": "movie"}]})
        listing = json.dumps([{"SubFormat": "srt", "SubSumCD": "1", "SubHearingImpaired": "0", "SubDownloadsCnt": "9",
                               "SubDownloadLink": "https://dl.opensubtitles.org/x.gz"}])
        get = self.fake_get({"suggestion": sug, "rest.opensubtitles.org/search/imdbid-1/": listing,
                             "dl.opensubtitles.org": gzip.compress(srt_text().encode())})
        self.assertEqual(PS.imdb_id("Some Film", 2001, get=get), "tt0000001")
        self.assertEqual(len(PS.fetch_public({"title": "Some Film", "year": 2001}, get=get)), 120)
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as z: z.writestr("a.srt", srt_text())
        link = base64.b64encode(b"https://subtitles.yts-subs.com/s.zip").decode()
        get2 = self.fake_get({"suggestion": sug, "yts-subs.com/movie-imdb/tt0000001": 'href="/subtitles/some-english-yify-1"',
                              "yts-subs.com/subtitles/some-english": f'data-link="{link}"', "subtitles.yts-subs.com": zbuf.getvalue()})
        self.assertEqual(len(PS.fetch_public({"title": "Some Film", "year": 2001}, get=get2)), 120)
        self.assertEqual(PS.fetch_public({"title": "Some Film", "year": 2001}, get=self.fake_get({})), [])

    def test_only_known_https_hosts(self):
        self.assertFalse(PS._ok_host("http://rest.opensubtitles.org/x"))
        self.assertFalse(PS._ok_host("https://evil.test/x"))
        self.assertTrue(PS._ok_host("https://dl.opensubtitles.org/x"))

    def test_public_srt_is_a_real_subtitle_origin(self):
        self.assertIn("public_srt", R.REAL_SUB_ORIGINS)
        self.assertIsNone(B.srt_caps_for_cut([(0, 1, "x")], 0, 5, "", "t", "whisper"))
        src = open(R.__file__).read()
        self.assertLess(src.index("OS.fetch_subs(plan, k)"), src.index("PS.fetch_public(plan, k)"))
        self.assertLess(src.index("PS.fetch_public(plan, k)"), src.index('log("S:stream")'))

    @unittest.skipUnless(os.environ.get("LIVE_SUBS_TITLE"), "live check: set LIVE_SUBS_TITLE and LIVE_SUBS_YEAR")
    def test_live_free_provider(self):
        PS.log = print
        cues = PS.fetch_public({"title": os.environ["LIVE_SUBS_TITLE"], "year": int(os.environ.get("LIVE_SUBS_YEAR") or 0) or None})
        self.assertGreaterEqual(len(cues), PS.MIN_CUES)


class WhisperCuesToAI(unittest.TestCase):
    def setUp(self):
        A.reset(); B._WCH.clear()
        self.saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"))}
        os.environ["GEMINI_API_KEY"] = "g1"
        self._fs, self._av = A.find_dialogue_in_subtitles, B.ai_verify

    def tearDown(self):
        A.find_dialogue_in_subtitles, B.ai_verify = self._fs, self._av
        for k in [k for k in os.environ if k.startswith(("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY"))]: os.environ.pop(k)
        os.environ.update(self.saved)

    def words(self, src, a, d):
        out = []
        t = 0.5
        while t < d - 1:
            abs_t = a + t
            txt = "so tell me what you really want." if int(abs_t) % 97 < 6 else "filler words here and there"
            for w in txt.split():
                x = B.W(w.strip(".")); x.raw = w; out.append((t, t + 0.25, x)); t += 0.3
            t += 1.2
        return out

    def test_cues_are_built_from_speech_and_cached(self):
        calls = []
        def words(src, a, d):
            calls.append(a); return self.words(src, a, d)
        cues = B.whisper_cues("x.mp4", 3000.0, 120.0, words=words)
        self.assertTrue(cues and all(b > a for a, b, _ in cues))
        self.assertTrue(all(2880 - 1 <= a <= 3121 + 60 for a, _, _ in cues))
        n = len(calls)
        B.whisper_cues("x.mp4", 3000.0, 120.0, words=words)
        self.assertEqual(len(calls), n)                                  # cached chunks

    def test_no_srt_anywhere_still_uses_the_ai_on_speech_cues(self):
        B._WCH.clear()
        fake = [(float(t), float(t) + 3, "so tell me what you really want") for t in range(2600, 3400, 7)]
        orig = B.whisper_cues
        B.whisper_cues = lambda src, ap, r, **k: fake
        seen = {}
        def fs(st, en, L, cap, approx=None, **k):
            seen["L"] = L; return {"a1": 3, "b2": 5, "st": L[3][0], "en": L[5][1], "provider": "gemini",
                                   "start_text": L[3][2], "end_text": L[5][2]}
        A.find_dialogue_in_subtitles = fs
        B.ai_verify = lambda src, L, s, hit, cap: {"st": hit["st"], "en": hit["en"], "verified": True, "method": "subtitle+vocals",
                                                   "ai": {"cues": [3, 5]}}
        try:
            m = B.ai_block("x.mp4", [], {"dialogue_start_text": "tell me what you want", "dialogue_end_text": None,
                                          "approx_time": "00:50:00"}, 3000.0, 24, {"scenes": [{"dialogue_start_text": "x"}]})
        finally:
            B.whisper_cues = orig
        self.assertIs(seen["L"], fake)
        self.assertEqual(m["ai"]["origin"], "whisper")
        self.assertIsNone(B.ai_block("x.mp4", [], {"dialogue_start_text": "x"}, None, 24, {"scenes": [{"dialogue_start_text": "x"}]}))


class CutCheck(unittest.TestCase):
    def setUp(self):
        A.reset()
        self.d = tempfile.mkdtemp()
        self._work, B.WORK = B.WORK, self.d
        self.saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GEMINI_API_KEY")}
        os.environ["GEMINI_API_KEY"] = "g1"

    def tearDown(self):
        B.WORK = self._work
        for k in [k for k in os.environ if k.startswith("GEMINI_API_KEY")]: os.environ.pop(k)
        os.environ.update(self.saved)

    def extract(self, src, t, out):
        from PIL import Image
        Image.new("RGB", (320, 180), (80, 80, 80)).save(out, "JPEG"); return out

    def m(self):
        ws = [(0.4 + i * 0.5, 0.7 + i * 0.5, B.W(w)) for i, w in enumerate("you never listen do you".split())]
        return {"st": 100.0, "en": 110.0, "ws": ws, "ws_st": 100.0, "verified": True}

    def test_one_call_strip_and_caption_lines(self):
        seen = []
        def post(url, body, headers):
            seen.append(body)
            txt = json.dumps({"ok": True, "confidence": 0.9, "reason": "fine", "trim_start_delta": -4, "trim_end_delta": 0.4})
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": txt}]}}]})
        frames = [(i, self.extract(None, 0, os.path.join(self.d, f"{i}.jpg"))) for i in range(4)]
        res = A.verify_dialogue_cut_with_gemini(frames, [(0.4, 2.7, "you never listen do you")], "plan", 10.0, post=post)
        self.assertEqual(len(seen), 1)
        self.assertEqual((res["trim_start_delta"], res["trim_end_delta"]), (-1.5, 0.4))     # clamped to +-1.5 s
        self.assertIn("[0.40-2.70] you never listen do you", seen[0]["contents"][0]["parts"][0]["text"])
        self.assertIsNone(A.parse_cut({"ok": "yes"}))

    def test_small_trim_applied_and_words_stay_inside(self):
        m = self.m()
        chk = lambda frames, lines, exp, d, sheet_path=None: {"ok": True, "confidence": 0.9, "trim_start_delta": 0.6,
                                                              "trim_end_delta": -1.0, "reason": ""}
        out = B.gemini_cut_qa("x.mp4", m, {"dialogue_start_text": "a"}, {}, extract=self.extract, check=chk)
        self.assertEqual(out["trim"], [0.6, -1.0])
        self.assertEqual((m["st"], m["en"]), (100.6, 109.0))
        self.assertTrue(all(0 <= a and b <= 8.45 for a, b, _ in m["ws"]))
        lines = B.cut_caption_lines(m, m["en"] - m["st"])
        self.assertTrue(all(0 <= a < b <= m["en"] - m["st"] for a, b, _ in lines))

    def test_wrong_scene_flagged_never_trimmed_and_failure_keeps_clip(self):
        m = self.m()
        chk = lambda *a, **k: {"ok": False, "confidence": 0.95, "trim_start_delta": 1.0, "trim_end_delta": 0, "reason": "credits"}
        out = B.gemini_cut_qa("x.mp4", m, {}, {}, extract=self.extract, check=chk)
        self.assertTrue(out["flagged"]); self.assertEqual(m["st"], 100.0)
        self.assertIsNone(B.gemini_cut_qa("x.mp4", m, {}, {}, extract=self.extract, check=lambda *a, **k: None))
        self.assertIsNone(B.gemini_cut_qa("x.mp4", m, {}, {}, extract=self.extract,
                                          check=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))))
        self.assertIsNone(B.gemini_cut_qa("x.mp4", m, {}, {"exact_cuts": [1]}, extract=self.extract, check=chk))
        tiny = lambda *a, **k: {"ok": True, "confidence": 1, "trim_start_delta": 1.5, "trim_end_delta": -1.5}
        short = {"st": 0.0, "en": 6.0, "ws": []}
        B.gemini_cut_qa("x.mp4", short, {}, {}, extract=self.extract, check=tiny)
        self.assertEqual((short["st"], short["en"]), (0.0, 6.0))                           # never below 4 s

    def test_all_keys_down_is_fail_open(self):
        frames = [(i, self.extract(None, 0, os.path.join(self.d, f"{i}.jpg"))) for i in range(4)]
        self.assertIsNone(A.verify_dialogue_cut_with_gemini(frames, [], "", 8.0, post=lambda *a: (429, "quota")))

    def test_wired_before_assembly(self):
        src = open(B.__file__).read()
        self.assertLess(src.index("cq_ = gemini_cut_qa(srcs[k_c], m_c, s_c, plan)"),
                        src.index("sc_chk = check_and_fix_scene_cuts(clips, srcs, infos)"))


if __name__ == "__main__":
    unittest.main()
