"""BiBi Dec 21: pre-download plan check, song fallback, QA list of dropped montage shots, 7-day same-title wait.
Run: python3 -m pytest -q tests/test_preflight_song_cooldown.py   (no network, no Telegram, no Drive)."""
import base64, hashlib, json, os, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "scripts"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
import preflight as PF  # noqa: E402
import plan_queue as pq  # noqa: E402
import build2 as B  # noqa: E402

PF.log = lambda *a, **k: None
B.log = lambda *a, **k: None
pq.log = lambda *a, **k: None

FILL = ["we should get going soon", "did you lock the back door", "the car is parked outside", "nobody saw a thing"]
CUES = [(i * 5.0, i * 5.0 + 3.5, f"{FILL[i % 4]} number {i}") for i in range(900)]
CUES[600] = (3000.0, 3003.5, "Nobody walks out of this room tonight.")
CUES[601] = (3005.0, 3008.5, "Not until the money is back on this table.")
CUES[602] = (3010.0, 3013.5, "Then we have a long night ahead of us.")


def plan(start="Nobody walks out of this room tonight.", end="Then we have a long night ahead of us.", ap="00:50:00",
         dur=10, moments=7, **kw):
    p = {"title": "Sample Film", "year": 2001, "content_type": "movie", "search_queries": ["Sample Film 2001"],
         "scenes": [{"order": 1, "episode": None, "dialogue_start_text": start, "dialogue_end_text": end,
                     "approx_time": ap, "max_clip_sec": 22}],
         "flashback": {"present": moments > 0, "duration_sec": dur,
                       "moments": [{"episode": None, "timestamp_or_dialogue": "01:00:%02d" % (i * 5)} for i in range(moments)]}}
    p.update(kw)
    return p


def boom(*a, **k):
    raise AssertionError("must not be called")


class Banned(unittest.TestCase):
    def test_synthetic_hash_blocks_title_sequel_and_query(self):
        bad = frozenset({hashlib.sha256(b"zorvex").hexdigest()})
        self.assertTrue(PF.is_banned({"title": "ZORVEX"}, bad))
        self.assertTrue(PF.is_banned({"title": "Zorvex II: Return"}, bad))            # sequel / longer name
        self.assertTrue(PF.is_banned({"title": "x", "search_queries": ["zorvex 2000 1080p"]}, bad))
        self.assertFalse(PF.is_banned({"title": "Zorvexa"}, bad))
        self.assertEqual(PF.title_hash("  Zorvex! "), hashlib.sha256(b"zorvex").hexdigest())

    def test_production_list_is_hash_only_and_used(self):
        self.assertTrue(PF.BANNED_TITLE_SHA256)
        for h in PF.BANNED_TITLE_SHA256:
            self.assertRegex(h, r"^[0-9a-f]{64}$")
        probe = os.environ.get("PF_BANNED_PROBE")       # box-only check; the plain name never lives in the repo
        if probe:
            self.assertTrue(PF.is_banned({"title": probe}))
        p = plan()
        self.assertFalse(PF.is_banned(p))

    def test_banned_plan_never_fetches_subtitles(self):
        bad = hashlib.sha256(b"zorvex").hexdigest()
        old = PF.BANNED_TITLE_SHA256
        PF.BANNED_TITLE_SHA256 = frozenset({bad})
        try:
            p, verdict, _ = PF.preflight_plan(plan(title="Zorvex"), fetchers=[boom], finder=boom)
        finally:
            PF.BANNED_TITLE_SHA256 = old
        self.assertEqual(verdict, "banned")

    def test_queue_skips_banned_before_download(self):
        src = open(pq.__file__).read()
        i = src.index("plan, pfv = run_preflight(plan, n, note)      # seconds, before any Telegram download")
        self.assertLess(i, src.index("ok, why, auth, cap = process(plan, f[\"id\"], n)"))


class LineFix(unittest.TestCase):
    def test_correct_lines_and_time_untouched(self):
        p, v, info = PF.preflight_plan(plan(), fetchers=[lambda pl, k: CUES], finder=boom)
        self.assertEqual(v, "ok"); self.assertEqual(info["fixes"], [])
        self.assertEqual(p["scenes"][0]["approx_time"], "00:50:00")

    def test_wrong_time_fixed_from_subtitles_without_ai(self):
        p, _, info = PF.preflight_plan(plan(ap="01:40:00"), fetchers=[lambda pl, k: CUES], finder=boom)
        self.assertEqual(p["scenes"][0]["approx_time"], "00:50:00")
        self.assertIn("s1:time", info["fixes"])

    def test_misquote_repaired_by_ai_before_download(self):
        seen = {}
        def finder(st, en, cues, cap, approx=None, env=None):
            seen["args"] = (st, en, cap, approx)
            return {"a1": 600, "b2": 602, "st": 3000.0, "en": 3013.5,
                    "start_text": cues[600][2], "end_text": cues[602][2]}
        first = [lambda pl, k: [], lambda pl, k: CUES]          # OpenSubtitles miss -> free public .srt
        p, v, info = PF.preflight_plan(plan(start="No one leaves this place tonight", end="long evening for all of us",
                                            ap="02:10:00"), fetchers=first, finder=finder)
        s = p["scenes"][0]
        self.assertEqual(s["dialogue_start_text"], "Nobody walks out of this room tonight.")
        self.assertEqual(s["dialogue_end_text"], "Then we have a long night ahead of us.")
        self.assertEqual(s["approx_time"], "00:50:00")
        self.assertIn("s1:ai", info["fixes"]); self.assertEqual(seen["args"][2], 22.0)

    def test_no_subtitles_never_blocks(self):
        p, v, info = PF.preflight_plan(plan(start="anything at all"), fetchers=[lambda pl, k: [], lambda pl, k: []], finder=boom)
        self.assertEqual(v, "ok"); self.assertIn("nosubs", info["fixes"])
        self.assertEqual(p["scenes"][0]["dialogue_start_text"], "anything at all")

    def test_ai_failure_keeps_plan(self):
        p, v, info = PF.preflight_plan(plan(start="completely different words here"), fetchers=[lambda pl, k: CUES],
                                       finder=lambda *a, **k: None)
        self.assertEqual(v, "ok"); self.assertIn("s1:nofix", info["fixes"])

    def test_exact_copy_and_music_only_skip_line_check(self):
        for extra in ({"exact_cuts": [{"kind": "dialogue", "start_sec": 1, "end_sec": 2}]}, {"mode": "music_only"}):
            p, v, _ = PF.preflight_plan(plan(**extra), fetchers=[boom], finder=boom)
            self.assertEqual(v, "ok")

    def test_montage_length_and_missing_shots(self):
        p, _, info = PF.preflight_plan(plan(dur=4), fetchers=[lambda pl, k: CUES], finder=boom)
        self.assertEqual(p["flashback"]["duration_sec"], 10); self.assertIn("mdur", info["fixes"])
        p, _, info = PF.preflight_plan(plan(dur=25), fetchers=[lambda pl, k: CUES], finder=boom)
        self.assertEqual(p["flashback"]["duration_sec"], 10)
        p, _, info = PF.preflight_plan(plan(moments=0, dur=None), fetchers=[lambda pl, k: CUES], finder=boom)
        self.assertEqual(len(p["flashback"]["moments"]), 7); self.assertTrue(p["flashback"]["present"])
        self.assertEqual(p["flashback"]["duration_sec"], 10)
        self.assertIn("mshots", info["fixes"])


class SongFallback(unittest.TestCase):
    def setUp(self):
        import tg_songs
        self.S = tg_songs

    def test_soft_songs_never_picked(self):
        for soft in ("Snowfall", "Hans Zimmer - Time", "Moon River", "Idea 10", "lofi piano chill"):
            self.assertIsNone(self.S.song_score(soft, "hype"))
        self.assertIsNone(self.S.fallback_index(["Snowfall", "Moon River"], "dark"))

    def test_mood_matched_hard_beat_pick(self):
        caps = ["Snowfall", "Moon River", "PASSO BEM SOLTO MEGA SLOWED", "STRUCT Slowed", "Velas Negras"]
        self.assertEqual(caps[self.S.fallback_index(caps, "swagger hype phonk")], "PASSO BEM SOLTO MEGA SLOWED")
        self.assertEqual(caps[self.S.fallback_index(caps, "intense aggressive")], "STRUCT Slowed")
        self.assertEqual(caps[self.S.fallback_index(caps, "dark villain")], "Velas Negras")

    def test_render_never_fails_on_missing_song(self):
        src = open(os.path.join(ROOT, "scripts", "render.py")).read()
        i = src.index("BiBi Dec 21: never fail on a missing song")
        self.assertLess(i, src.index('log("SONG:fallback")'))
        self.assertNotIn('if sp.get("name"): log("E:song"); raise', src)
        self.assertIn('"mood": a.get("song_mood")', open(os.path.join(ROOT, "scripts", "plan_tools.py")).read())
        tg = open(self.S.__file__).read()
        self.assertLess(tg.index('print("SG:pickx")'), tg.index('print("SG:fallback")'))
        self.assertLess(tg.index('print("SG:fallback")'), tg.index('print("SG:pickr")'))


class VisionRejected(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self._work, B.WORK = B.WORK, self.d
        self._env = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = "g1"
        self.moments = [(0, 1000.0), (0, 2000.0), (0, 3000.0), (0, 4000.0)]

    def tearDown(self):
        B.WORK = self._work
        if self._env is None: os.environ.pop("GEMINI_API_KEY", None)
        else: os.environ["GEMINI_API_KEY"] = self._env

    def extract(self, src, t, out):
        from PIL import Image
        Image.new("RGB", (64, 36), (90, 90, 90)).save(out, "JPEG"); return out

    def test_rejected_and_replacement_seconds_recorded(self):
        vet = lambda frames, ctx, sheet_path=None, **k: {"reject": [1], "ranked": [5, 4, 0, 2, 3], "model": "m"}
        out = B.vision_vet_moments({}, {0: "x"}, self.moments, 4, lambda k: (90.0, 6000.0), lambda k, t, d: True,
                                   extract=self.extract, vet=vet)
        rj = B.QA["vision_rejected"]
        self.assertEqual(len(rj), 1); self.assertEqual(rj[0]["sec"], 2000.0)
        self.assertIn((0, rj[0]["replaced_by"]), out)
        self.assertEqual(B.QA["vision"]["rejected"], 1)
        self.assertEqual(set(rj[0]), {"sec", "replaced_by"})                     # seconds only, no text

    def test_explicit_swap_recorded(self):
        vet = lambda frames, ctx, sheet_path=None, **k: {"reject": [2], "ranked": [5, 0, 1, 3, 4], "model": "m"}
        out = B.vision_vet_moments({}, {0: "x"}, self.moments, 4, lambda k: (90.0, 6000.0), lambda k, t, d: True,
                                   explicit=True, extract=self.extract, vet=vet)
        self.assertEqual(B.QA["vision_rejected"], [{"sec": 3000.0, "replaced_by": out[2][1]}])


class TitleCooldown(unittest.TestCase):
    def setUp(self):
        self._allow = os.environ.pop("ALLOW_SAME_TITLE", None)

    def tearDown(self):
        os.environ.pop("ALLOW_SAME_TITLE", None)
        if self._allow is not None: os.environ["ALLOW_SAME_TITLE"] = self._allow

    def test_recent_title_waits_7_days_and_state_has_no_title(self):
        now = 2_000_000_000
        st = pq.record_title_done({}, "Sample Film", now=now - 2 * 86400)
        self.assertNotIn("sample", json.dumps(st).lower())
        until = pq.title_cooldown_until(st, {}, "  SAMPLE film ", now=now)
        self.assertEqual(until, now - 2 * 86400 + 7 * 86400)
        self.assertIsNone(pq.title_cooldown_until(st, {}, "Other Film", now=now))
        self.assertIsNone(pq.title_cooldown_until(st, {}, "Sample Film", now=now + 6 * 86400))

    def test_history_dates_also_count(self):
        now = time.time()
        today = time.strftime("%Y-%m-%d", time.gmtime(now))
        self.assertIsNotNone(pq.title_cooldown_until({}, {"items": [{"title": "Sample Film", "date": today}]}, "Sample Film", now=now))
        self.assertIsNone(pq.title_cooldown_until({}, {"items": [{"title": "Sample Film", "date": "2001-01-01"}]}, "Sample Film", now=now))

    def test_waiting_plan_skipped_on_schedule_and_allowed_on_manual_flag(self):
        files = [{"id": "a", "mt": "m1", "ct": "c1", "name": "plan_a.json"}, {"id": "b", "mt": "m1", "ct": "c2", "name": "plan_b.json"}]
        st = {"plans": {"a": {"mt": "m1", "status": "retry", "attempts": 0, "reason": "cooldown", "cool_until": time.time() + 3600}}}
        self.assertEqual([f["id"] for f in pq.unprocessed(st, files)], ["b"])          # next plan in the queue goes first
        os.environ["ALLOW_SAME_TITLE"] = "1"
        self.assertEqual([f["id"] for f in pq.unprocessed(st, files)], ["a", "b"])
        os.environ["ALLOW_SAME_TITLE"] = "0"
        st["plans"]["a"]["cool_until"] = time.time() - 1                                # 7 days over -> eligible again
        self.assertEqual([f["id"] for f in pq.unprocessed(st, files)], ["a", "b"])

    def test_workflow_input_and_queue_wiring(self):
        wf = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        self.assertIn("allow_same_title:", wf); self.assertIn("ALLOW_SAME_TITLE:", wf)
        src = open(pq.__file__).read()
        self.assertEqual(pq.TITLE_COOLDOWN_DAYS, 7)
        self.assertIn('reason="cooldown", cool_until=int(until)', src)
        self.assertIn("record_title_done(st, plan[\"title\"])", src)


if __name__ == "__main__":
    unittest.main()
