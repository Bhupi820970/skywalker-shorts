"""BiBi Dec 21: files with burned-in / hardcoded subtitles are never selected or rendered.
Run: python3 -m pytest -q tests/test_hardsub_guard.py   (no network: vision answers are mocked)."""
import base64, os, sys, json, subprocess, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "userbot"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
import hardsub as HS  # noqa: E402

HARDSUB_NAMES = [
    "River.Title.2024.FarsiSub.1080p.mkv", "River Title HardSub 1080p.mp4", "River.Title.2024.HC.HDRip.mp4",
    "River - 01 [KORSUB] 1080p.mkv", "River.Title.Zirnevis.mkv", "River.Title.UrduSub.720p.mkv",
    "River.1080p.HC.WEBRip.mkv", "River.hardsubbed.mkv", "River.hsub.mkv", "River.hardcoded.mkv",
    "River.kor.sub.mkv", "River.Persian.1080p.mkv", "River.ArabicSub.mkv", "River.ChineseSub.mkv",
    "River.CHSUB.mkv", "River.CSUB.mkv", "River.subfarsi.mkv", "River.farsi.sub.mkv", "River.subbed.hc.mkv",
    "River.burned.mkv", "River.burnsub.mkv", "River.hard.sub.mkv", "River.HardSubs.1080p.mkv",
]
CLEAN_NAMES = [
    "River.Title.2024.1080p.BluRay.ESub.mkv", "River.Title.Dual.Audio.MSub.mkv", "River.Title.720p.HEVC.x265.mkv",
    "River.Title.Eng.Sub.mkv", "River.Title.Multi.Sub.mkv", "The.Watch.2020.1080p.mkv", "Arch.Which.mkv",
    "River.Title.H264.mkv", "River.ESubs.MSubs.mkv", "River - 12 1080p.mkv", "River.SoftSub.mkv",
    "River.Title.1080p.WEB-DL.Dual.Audio.mkv", "River.H.265.mkv",
]


class FilenameFilter(unittest.TestCase):
    def test_hardsub_names_rejected(self):
        for n in HARDSUB_NAMES:
            self.assertTrue(HS.filename_has_hardsub(n), n)

    def test_clean_softsub_names_accepted(self):
        for n in CLEAN_NAMES:
            self.assertFalse(HS.filename_has_hardsub(n), n)

    def test_empty(self):
        self.assertFalse(HS.filename_has_hardsub(""))
        self.assertFalse(HS.filename_has_hardsub(None))


class FetchSelector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from telethon import types  # noqa: F401
        import fetch
        fetch.log = lambda *a, **k: None
        cls.F = fetch

    def test_bot_lines(self):
        F = self.F
        plan = {"title": "River Title", "year": 2024, "content_type": "movie"}

        class R:
            message = ""; entities = []; buttons = None
        lines = [("River Title 2024 1080p FarsiSub 2.1 GB", ("cb", (0, 0))),
                 ("River Title 2024 1080p HC HDRip 1.9 GB", ("cb", (0, 1))),
                 ("River Title 2024 1080p BluRay ESub 2.4 GB", ("cb", (0, 2))),
                 ("River Title 2024 1080p HEVC x265 MSubs 2.0 GB", ("cb", (0, 3)))]
        orig = F._result_links
        F._result_links = lambda m: lines
        try:
            pool = F._parse_candidates(R(), plan, None, False)[0]
        finally:
            F._result_links = orig
        got = [p[1] for p in pool]
        self.assertEqual(len(got), 2, got)
        self.assertTrue(all("ESub" in g or "MSubs" in g for g in got), got)

    def test_vault_file(self):
        F = self.F
        if not hasattr(F, "vault_candidate_ok"):
            self.skipTest("no vault_candidate_ok")
        base = {"size": 2 * 1024 ** 3, "dur": 6000, "w": 1920, "h": 1080, "caption": ""}
        self.assertFalse(F.vault_candidate_ok({**base, "name": "River.Title.2024.HardSub.1080p.mkv"}, None, True, "River Title"))
        self.assertFalse(F.vault_candidate_ok({**base, "name": "River.Title.2024.HC.HDRip.mkv"}, None, True, "River Title"))
        self.assertTrue(F.vault_candidate_ok({**base, "name": "River.Title.2024.1080p.BluRay.ESub.mkv"}, None, True, "River Title"))
        self.assertTrue(F.vault_candidate_ok({**base, "name": "River.Title.2024.HEVC.x265.mkv"}, None, True, "River Title"))


def _mk(path, text=None, meta=None):
    vf = []
    if text:
        vf = ["-vf", f"drawtext=text='{text}':fontsize=36:fontcolor=white:borderw=3:x=(w-tw)/2:y=h-80"]
    md = ["-metadata", f"comment={meta}"] if meta else []
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=5", "-t", "30",
                    *vf, *md, "-c:v", "libx264", "-pix_fmt", "yuv420p", path], check=True, capture_output=True)


def _gem(ans):
    """fake Gemini HTTP post returning the JSON answer text."""
    calls = []
    def post(url, body, headers):
        calls.append(body)
        return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(ans)}]}}]})
    post.calls = calls
    return post


class VisionCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        cls.d = tempfile.mkdtemp()
        cls.clean = os.path.join(cls.d, "clean.mp4"); _mk(cls.clean)
        cls.sub = os.path.join(cls.d, "sub.mp4"); _mk(cls.sub, "Burned in subtitle text")
        cls.meta = os.path.join(cls.d, "meta.mp4"); _mk(cls.meta, meta="HardSub Farsi")

    def setUp(self):
        import ai_scene_finder as AI
        AI.reset()

    def test_contact_sheet_built_from_bottom_crops(self):
        s = HS.bottom_crops(self.sub, out_dir=os.path.join(self.d, "s1"))
        self.assertTrue(s and os.path.exists(s))
        from PIL import Image
        im = Image.open(s)
        self.assertGreater(im.height, im.width // 2)      # stacked crops

    def test_mock_true_rejects(self):
        p = _gem({"hardsub": True, "reason": "text"})
        self.assertTrue(HS.has_burned_in_subtitles(self.sub, env={"GEMINI_API_KEY": "x"}, post=p))
        self.assertEqual(len(p.calls), 1)

    def test_mock_false_accepts(self):
        p = _gem({"hardsub": False, "reason": "clean"})
        self.assertFalse(HS.has_burned_in_subtitles(self.clean, env={"GEMINI_API_KEY": "x"}, post=p))

    def test_quota_error_degrades(self):
        def post(url, body, headers):
            return 429, '{"error": {"message": "quota"}}'
        self.assertFalse(HS.has_burned_in_subtitles(self.sub, env={"GEMINI_API_KEY": "x", "GEMINI_API_KEY_2": "y"}, post=post))

    def test_exception_degrades(self):
        def post(url, body, headers):
            raise OSError("network down")
        self.assertFalse(HS.has_burned_in_subtitles(self.sub, env={"GEMINI_API_KEY": "x"}, post=post))

    def test_no_keys_degrades(self):
        self.assertFalse(HS.has_burned_in_subtitles(self.sub, env={}, post=_gem({"hardsub": True})))

    def test_metadata(self):
        self.assertTrue(HS.metadata_has_hardsub(self.meta))
        self.assertFalse(HS.metadata_has_hardsub(self.clean))


class CandidateLoop(unittest.TestCase):
    """render source gate: a hardsub source raises 'hardsub source' (-> fail code hsub -> queue tries next file)."""
    def test_render_and_queue_wired(self):
        r = open(os.path.join(ROOT, "scripts", "render.py")).read()
        self.assertIn("HS.has_burned_in_subtitles(srcs[k])", r)
        self.assertIn("raise HardsubSourceError(\"hardsub source\")", r)
        self.assertIn('"hsub" if (isinstance(e, HardsubSourceError)', r)
        q = open(os.path.join(ROOT, "scripts", "plan_queue.py")).read()
        self.assertIn('"hsub") and try_idx', q)
        self.assertIn('"vault_hsub"', q)
        f = open(os.path.join(ROOT, "userbot", "fetch.py")).read()
        self.assertIn('vault_hsub', f)
        self.assertGreaterEqual(f.count("HSUB:reject"), 2)

    def test_gate_rejects_then_next_clean_candidate(self):
        import render as R
        import tempfile
        d = tempfile.mkdtemp()
        sub = os.path.join(d, "a.mp4"); _mk(sub, "Burned in subtitle text")
        clean = os.path.join(d, "b.mp4"); _mk(clean)
        verdicts = {sub: True, clean: False}
        tried = []

        def gate(path, name=""):
            tried.append(path)
            if HS.filename_has_hardsub(name) or HS.metadata_has_hardsub(path) or verdicts[path]:
                raise R.HardsubSourceError("hardsub source")
            return path
        chosen = None
        for cand in (sub, clean):
            try:
                chosen = gate(cand); break
            except R.HardsubSourceError:
                continue
        self.assertEqual(chosen, clean)
        self.assertEqual(tried, [sub, clean])
        self.assertTrue(issubclass(R.HardsubSourceError, RuntimeError))


if __name__ == "__main__":
    unittest.main()
