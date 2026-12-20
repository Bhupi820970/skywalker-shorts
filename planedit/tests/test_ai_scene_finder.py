"""BiBi Dec 21: AI scene finder (Gemini -> Groq -> OpenRouter -> local matcher) over the REAL subtitle cues.
Run: python3 -m pytest -q tests/test_ai_scene_finder.py   (no network: every HTTP call is simulated)."""
import json, os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "a" * 44)
import ai_scene_finder as A  # noqa: E402
import build2 as B  # noqa: E402

A.log = lambda *a, **k: None
B.log = lambda *a, **k: None
B.note = lambda *a, **k: None

FILLER = ["we should get going soon", "did you lock the back door", "the car is parked outside",
          "I will call you tomorrow", "nobody knows about the cellar", "pass me the salt please"]
CUES = [(i * 5.0, i * 5.0 + 3.5, f"{FILLER[i % len(FILLER)]} number {i}") for i in range(1200)]
T0 = 840                       # the real passage: cues 840..842 (~70 min in)
CUES[T0] = (T0 * 5.0, T0 * 5.0 + 3.5, "Write your damn name on that card for me.")
CUES[T0 + 1] = (T0 * 5.0 + 5, T0 * 5.0 + 8.5, "I don't have anything to write with.")
CUES[T0 + 2] = (T0 * 5.0 + 10, T0 * 5.0 + 13.5, "Exactly. That is the whole trick, my friend.")
START, END = "Write your name on that card for me", "Exactly, that's the whole trick my friend"
ENV = {"GEMINI_API_KEY": "g1", "GEMINI_API_KEY_2": "g2", "GEMINI_API_KEY_3": "", "GEMINI_API_KEY_9": "g9",
       "GROQ_API_KEY": "q1", "GROQ_API_KEY_2": "q2", "OPENROUTER_API_KEY": "o1"}


def gem_ok(a1, b2):
    txt = json.dumps({"start_cue": a1, "end_cue": b2, "confidence": 0.9, "montage_sec": [100.0, T0 * 5.0 + 2, 5000.0]})
    return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": txt}]}}]})


def chat_ok(a1, b2):
    return 200, json.dumps({"choices": [{"message": {"content": json.dumps({"start_cue": a1, "end_cue": b2})}}]})


class Recorder:
    def __init__(self, plan):
        self.plan, self.calls = plan, []

    def __call__(self, url, body, headers):
        prov = "gemini" if "generativelanguage" in url else ("groq" if "groq" in url else "openrouter")
        self.calls.append((prov, url, body))
        return self.plan(prov, url, body, headers, len(self.calls))


class Finder(unittest.TestCase):
    def setUp(self):
        A.reset()

    def test_finds_real_cues_when_time_is_an_hour_off_and_wording_differs(self):
        rec = Recorder(lambda prov, url, body, h, n: gem_ok(T0, T0 + 2))
        hit = A.find_span(START, END, CUES, 24, approx="00:10:00", env=ENV, post=rec)
        self.assertEqual((hit["a1"], hit["b2"], hit["provider"]), (T0, T0 + 2, "gemini"))
        self.assertEqual((hit["st"], hit["en"]), (CUES[T0][0], CUES[T0 + 2][1]))
        self.assertEqual(hit["montage_sec"], [100.0, 5000.0])     # suggestion inside the dialogue scene dropped
        self.assertEqual(len(rec.calls), 1)
        self.assertIn(A.GEMINI_MODELS[0] + ":generateContent", rec.calls[0][1])
        sent = rec.calls[0][2]["contents"][0]["parts"][0]["text"]
        self.assertIn(f"c{T0} [", sent)                              # whole subtitle file went to Gemini
        self.assertIn("c1199 [", sent)

    def test_key_numbers_up_to_15_are_used(self):
        k = A.keys({"GEMINI_API_KEY": "a", "GEMINI_API_KEY_15": "b", "GEMINI_API_KEY_16": "c", "GROQ_API_KEY_2": "d"})
        self.assertEqual([i for i, _ in k["gemini"]], [1, 15])
        self.assertEqual([i for i, _ in k["groq"]], [2])
        self.assertFalse(A.enabled({}))
        self.assertTrue(A.enabled({"OPENROUTER_API_KEY_3": "x"}))

    def test_429_rotates_keys_and_models_then_groq_then_openrouter(self):
        def plan(prov, url, body, h, n):
            if prov in ("gemini", "groq"):
                return 429, '{"error": {"status": "RESOURCE_EXHAUSTED"}}'
            return chat_ok(T0, T0 + 2)
        rec = Recorder(plan)
        hit = A.find_span(START, END, CUES, 24, env=ENV, post=rec)
        self.assertEqual(hit["provider"], "openrouter")
        provs = [c[0] for c in rec.calls]
        self.assertEqual(provs.count("gemini"), 3 * len(A.GEMINI_MODELS))     # keys 1, 2, 9 x every model
        self.assertEqual(provs.count("groq"), 2 * len(A.GROQ_MODELS))
        self.assertEqual(provs[-1], "openrouter")
        self.assertEqual(provs, sorted(provs, key=["gemini", "groq", "openrouter"].index))
        rec2 = Recorder(plan)                                    # same run: exhausted pairs are not called again
        A.find_span(START, END, CUES, 24, env=ENV, post=rec2)
        self.assertEqual({c[0] for c in rec2.calls}, {"openrouter"})
        A.reset()                                                # next run (fresh memory): Gemini first again
        rec3 = Recorder(lambda prov, url, body, h, n: gem_ok(T0, T0 + 2))
        self.assertEqual(A.find_span(START, END, CUES, 24, env=ENV, post=rec3)["provider"], "gemini")

    def test_everything_out_of_quota_gives_none_for_local_matcher(self):
        rec = Recorder(lambda prov, url, body, h, n: (503, "overloaded"))
        self.assertIsNone(A.find_span(START, END, CUES, 24, env=ENV, post=rec))
        A.reset()
        bad_key = Recorder(lambda prov, url, body, h, n: (400, '{"error": "API key not valid"}'))
        self.assertIsNone(A.find_span(START, END, CUES, 24, env=ENV, post=bad_key))
        self.assertEqual(sum(1 for c in bad_key.calls if c[0] == "gemini"), 3)    # a bad key skips its other models

    def test_live_model_list_and_retired_model_skipped_on_every_key(self):
        self.assertEqual(A.GEMINI_MODELS[:2], ["gemini-flash-lite-latest", "gemini-3.5-flash-lite"])
        self.assertFalse([m for m in A.GEMINI_MODELS if m.startswith(("gemini-2.0", "gemini-2.5"))])
        first = A.GEMINI_MODELS[0]
        def plan(prov, url, body, h, n):
            if first + ":" in url:
                return 404, '{"error": {"code": 404, "message": "model is no longer available"}}'
            return gem_ok(T0, T0 + 2)
        rec = Recorder(plan)
        self.assertEqual(A.find_span(START, END, CUES, 24, env=ENV, post=rec)["model"], A.GEMINI_MODELS[1])
        rec2 = Recorder(plan)
        A.find_span(START, END, CUES, 24, env={"GEMINI_API_KEY_2": "g2"}, post=rec2)
        self.assertFalse([c for c in rec2.calls if first + ":" in c[1]])      # gone for every key this run

    def test_no_subtitles_or_no_keys_never_calls_out(self):
        rec = Recorder(lambda *a: self.fail("no call expected"))
        self.assertIsNone(A.find_span(START, END, [], 24, env=ENV, post=rec))
        self.assertIsNone(A.find_span(START, END, CUES, 24, env={}, post=rec))

    def test_made_up_answers_rejected_then_good_one_used(self):
        blk = {"start": START, "end": END}
        self.assertIsNone(A.validate({"start_cue": 5000, "end_cue": 5002}, CUES, blk, 24))   # cue does not exist
        self.assertIsNone(A.validate({"start_cue": T0 + 2, "end_cue": T0}, CUES, blk, 24))   # backwards
        self.assertIsNone(A.validate({"start_cue": T0, "end_cue": T0}, CUES, blk, 24))       # < 4 s
        self.assertIsNone(A.validate({"start_cue": T0, "end_cue": T0 + 30}, CUES, blk, 24))  # far too long
        self.assertIsNone(A.validate({"start_cue": 10, "end_cue": 12}, CUES, blk, 24))       # other words
        self.assertIsNone(A.validate({"start_cue": "x"}, CUES, {"start": START}, 24))
        self.assertEqual(A.validate({"start_cue": T0, "end_cue": T0 + 2}, CUES, blk, 24), (T0, T0 + 2))
        answers = [gem_ok(5000, 5002), gem_ok(T0 + 2, T0), gem_ok(10, 12),
                   (200, json.dumps({"candidates": [{"content": {"parts": [{"text": "sorry, no idea"}]}}]}))]
        rec = Recorder(lambda prov, url, body, h, n: answers[n - 1] if n <= 3 else gem_ok(T0, T0 + 2))
        hit = A.find_span(START, END, CUES, 24, env=ENV, post=rec)
        self.assertEqual((hit["a1"], hit["b2"]), (T0, T0 + 2))
        A.reset()
        rec = Recorder(lambda prov, url, body, h, n: answers[(n - 1) % len(answers)])
        self.assertIsNone(A.find_span(START, END, CUES, 24, env=ENV, post=rec))
        self.assertEqual(len(rec.calls), A.MAX_ANSWERS)

    def test_small_providers_get_a_shortlist_holding_the_scene(self):
        idx = A.shortlist(CUES, START, END)
        self.assertLessEqual(len(idx), A.SMALL_CUES_MAX)
        self.assertTrue({T0, T0 + 2} <= set(idx))


DLG_PLAN = {"scenes": [{"order": 1, "dialogue_start_text": START, "dialogue_end_text": END}]}


class BuildWiring(unittest.TestCase):
    def setUp(self):
        A.reset()
        self._env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self._mb, self._fs = B.match_block, A.find_span

    def tearDown(self):
        B.match_block, A.find_span = self._mb, self._fs
        for k, v in self._env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def test_bypass_exact_copy_and_scene_only_plans(self):
        self.assertTrue(A.bypass({"exact_cuts": [{"src": "a", "t": 1}], "scenes": DLG_PLAN["scenes"]}))
        self.assertTrue(A.bypass({"scenes": [], "flashback": {"present": True}}))
        self.assertTrue(A.bypass({"timeline": [{"type": "beat_montage"}]}))
        self.assertFalse(A.bypass(DLG_PLAN))
        A.find_span = lambda *a, **k: self.fail("finder must not run")
        s = DLG_PLAN["scenes"][0]
        self.assertIsNone(B.ai_block("x.mp4", CUES, s, 600.0, 24, {"exact_cuts": [{"t": 1}], "scenes": [s]}))
        self.assertIsNone(B.ai_block("x.mp4", CUES, s, 600.0, 24, {"scenes": []}))

    def test_ai_span_is_checked_by_audio_with_the_real_cue_words(self):
        A.find_span = lambda *a, **k: {"a1": T0, "b2": T0 + 2, "st": CUES[T0][0], "en": CUES[T0 + 2][1],
                                        "provider": "gemini", "montage_sec": []}
        seen = {}
        def mb(src, L, st_txt, en_txt, ap, pad, cap):
            seen.update(L=L, st=st_txt, en=en_txt, ap=ap)
            return {"st": ap - 0.2, "en": ap + 14, "verified": True, "method": "subtitle+vocals", "ws": [], "caption": [],
                    "matched": "", "heard": ""}
        B.match_block = mb
        m = B.ai_block("x.mp4", CUES, DLG_PLAN["scenes"][0], 600.0, 24, DLG_PLAN)
        self.assertEqual(seen["L"], CUES[T0:T0 + 3])
        self.assertEqual((seen["st"], seen["en"], seen["ap"]), (CUES[T0][2], CUES[T0 + 2][2], CUES[T0][0]))
        self.assertEqual(m["ai"]["provider"], "gemini")

    def test_audio_disagrees_or_finder_none_falls_back(self):
        A.find_span = lambda *a, **k: {"a1": T0, "b2": T0 + 2, "st": 0, "en": 0, "provider": "groq"}
        B.match_block = lambda *a, **k: {"verified": False, "unverified": True, "method": "subtitle_only", "st": 1.0}
        self.assertIsNone(B.ai_block("x.mp4", CUES, DLG_PLAN["scenes"][0], 600.0, 24, DLG_PLAN))
        A.find_span = lambda *a, **k: None
        self.assertIsNone(B.ai_block("x.mp4", CUES, DLG_PLAN["scenes"][0], 600.0, 24, DLG_PLAN))
        self.assertIsNone(B.ai_block("x.mp4", [], DLG_PLAN["scenes"][0], 600.0, 24, DLG_PLAN))

    def test_build_tries_ai_first_then_local_matcher(self):
        src = open(B.__file__).read()
        self.assertIn("m = ai_block(srcs[k], Ls, s, ap, cap, plan) or \\", src)

    def test_workflow_passes_all_key_slots(self):
        y = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        for n in ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{i}" for i in range(2, 16)] + \
                 ["GROQ_API_KEY", "GROQ_API_KEY_2", "OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2", "OPENROUTER_API_KEY_3"]:
            self.assertIn(n + ": " + chr(36) + "{{ secrets." + n + " }}", y)


if __name__ == "__main__":
    unittest.main()
