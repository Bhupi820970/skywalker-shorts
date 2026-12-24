"""BiBi Dec 21: own vault first, loose file-name matching, saved vault reference reused, movie bot only as last resort.
Run: python3 -m pytest -q tests/test_vault_first.py   (no network, no Telegram: a fake client stands in)."""
import asyncio, base64, os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "userbot"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
from telethon import types  # noqa: E402
import fetch as F  # noqa: E402

F.log = lambda *a, **k: None
GB = 1024 ** 3
TITLE = "Sample Heist Story"            # "sample" is also a release tag: own title words never count as tags


class Doc:
    def __init__(self, name, size=2 * GB, w=1920, h=800, dur=7200):
        self.mime_type = "video/x-matroska"; self.size = size
        self.attributes = [types.DocumentAttributeFilename(file_name=name),
                           types.DocumentAttributeVideo(duration=dur, w=w, h=h)]


class Msg:
    def __init__(self, mid, name, caption="", **kw):
        self.id = mid; self.document = Doc(name, **kw); self.message = caption; self.media = None


class FakeClient:
    def __init__(self, msgs):
        self.msgs = msgs; self.scans = 0; self.gets = []

    async def get_messages(self, vault, ids=None):
        self.gets.append(ids)
        return next((m for m in self.msgs if m.id == ids), None)

    async def iter_messages(self, vault, limit=None):
        self.scans += 1
        for m in sorted(self.msgs, key=lambda m: -m.id):
            yield m


def plan(title="Sample Heist Story", year=2013, **kw):
    p = {"title": title, "year": year, "content_type": "movie", "scenes": [{"dialogue_start_text": "hello there"}]}
    p.update(kw); return p


class VaultFirst(unittest.TestCase):
    def setUp(self):
        self.lang = []
        async def lang(c, m):
            self.lang.append(m.id); return "unk"
        self._lc, F._lang_check = F._lang_check, lang
        async def pic(c, m, state, name=""):
            return True
        self._pic, F._picture_ok = F._picture_ok, pic
        self._skip = os.environ.pop("SKIP_VAULT_IDS", None)

    def tearDown(self):
        F._lang_check = self._lc
        F._picture_ok = self._pic
        if self._skip is not None: os.environ["SKIP_VAULT_IDS"] = self._skip

    def run_(self, c, p, st, ep=None):
        return asyncio.run(F.from_vault(c, "vault", p, ep, st))

    def test_loose_names_match_without_english_tag(self):
        p = plan()
        for name in ("Sample.Heist.Story.2013.1080p.BluRay.x264.mkv", "[Org] Sample_Heist_Story (2013) 720p.mkv",
                     "SampleHeistStory.2013.2160p.HDR.mkv", "Sample Heist Story 1080p Multi Audio.mkv"):
            self.assertTrue(F.matches(p, name, None, loose=True), name)
        self.assertFalse(F.matches(p, "Sample.Heist.Story.1985.1080p.mkv", None, loose=True))   # other film, other year
        self.assertFalse(F.matches(p, "Another.Film.2013.1080p.mkv", None, loose=True))

    def test_candidate_rules(self):
        ok = F.vinfo(Msg(1, "Sample.Heist.Story.2013.720p.BluRay.mkv", w=1280, h=536))
        self.assertTrue(F.vault_candidate_ok(ok, None, False, TITLE))                    # 720p is fine for the render
        self.assertFalse(F.vault_candidate_ok(F.vinfo(Msg(2, "Sample.Heist.Story.2013.Trailer.mkv")), None, False, TITLE))
        self.assertFalse(F.vault_candidate_ok(F.vinfo(Msg(8, "Other.Story.2013.Sample.mkv")), None, False, "Other Story"))
        self.assertFalse(F.vault_candidate_ok(F.vinfo(Msg(3, "Sample.Heist.Story.2013.HDCAM.mkv")), None, False, TITLE))
        self.assertFalse(F.vault_candidate_ok(F.vinfo(Msg(4, "Sample.Heist.Story.2013.480p.mkv", w=854, h=480)), None, False, TITLE))
        self.assertFalse(F.vault_candidate_ok(F.vinfo(Msg(5, "Sample.Heist.Story.2013.Hindi.mkv")), None, False, TITLE))
        self.assertTrue(F.vault_candidate_ok(F.vinfo(Msg(6, "Sample.Heist.Story.2013.Hindi.English.mkv")), None, False, TITLE))
        self.assertTrue(F.vault_candidate_ok(F.vinfo(Msg(7, "Sample.Heist.Story.2013.Hindi.mkv")), None, True, TITLE))   # music-only edit

    def test_vault_file_used_and_reference_saved(self):
        c = FakeClient([Msg(10, "Other.Film.2013.1080p.mkv"), Msg(11, "sample_heist_story.2013.720p.bluray.mkv")])
        st = {}
        mid, key = self.run_(c, plan(), st)
        self.assertEqual(mid, 11)
        self.assertEqual(st["vault_index"][F.loose_key(plan(), None)], 11)

    def test_second_plan_same_movie_reuses_reference_without_scan(self):
        c = FakeClient([Msg(11, "x.mkv", caption="")])                         # name no longer matches anything
        st = {"vault_ver": 3, "vault_index": {F.loose_key(plan(), None): 11}}
        mid, _ = self.run_(c, plan(title="Sample Heist Story"), st)
        self.assertEqual(mid, 11); self.assertEqual(c.scans, 0)               # saved reference, no vault scan, no bot
        self.assertEqual(c.gets, [11])

    def test_loose_key_ignores_punctuation_and_quality_words(self):
        self.assertEqual(F.loose_key(plan(title="Sample: Heist-Story"), None), F.loose_key(plan(title="Sample Heist Story"), None))
        self.assertNotEqual(F.loose_key(plan(year=2013), None), F.loose_key(plan(year=1985), None))

    def test_failed_reference_skipped_then_other_vault_file(self):
        c = FakeClient([Msg(11, "Sample.Heist.Story.2013.1080p.mkv"), Msg(12, "Sample.Heist.Story.2013.2160p.mkv")])
        st = {"vault_ver": 3, "vault_index": {F.loose_key(plan(), None): 12}}
        os.environ["SKIP_VAULT_IDS"] = "12"                                     # this file failed (noeng/dlg/lowres) on retry
        try:
            mid, _ = self.run_(c, plan(), st)
        finally:
            os.environ.pop("SKIP_VAULT_IDS", None)
        self.assertEqual(mid, 11)

    def test_no_english_file_skipped_and_remembered(self):
        async def lang(c, m): return "no" if m.id == 12 else "eng"
        F._lang_check = lang
        c = FakeClient([Msg(11, "Sample.Heist.Story.2013.1080p.mkv"), Msg(12, "Sample.Heist.Story.2013.2160p.mkv")])
        st = {}
        mid, _ = self.run_(c, plan(), st)
        self.assertEqual(mid, 11); self.assertIn(12, st["vault_noeng"]); self.assertIn(11, st["vault_eng_ids"])

    def test_only_miss_reaches_bot(self):
        c = FakeClient([Msg(10, "Other.Film.2013.1080p.mkv")])
        mid, _ = self.run_(c, plan(), {})
        self.assertIsNone(mid)
        src = open(F.__file__).read()
        i = src.index("mid, key = await from_vault(c, vault, plan, ep, state)")
        self.assertLess(i, src.index("mid = await from_bot(c, vault, plan, ep, state)"))
        self.assertIn("state[\"vault_index\"][loose_key(plan, ep)] = mid", src)


if __name__ == "__main__":
    unittest.main()
