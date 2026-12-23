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


def gem_ok(a1, b2, conf=0.9):
    txt = json.dumps({"start_cue": a1, "end_cue": b2, "confidence": conf, "montage_sec": [100.0, T0 * 5.0 + 2, 5000.0]})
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
        self.assertIsNone(A.validate({"start_cue": 10, "end_cue": 12}, CUES, blk, 24))       # other words, low confidence
        self.assertIsNone(A.validate({"start_cue": 10, "end_cue": 12, "confidence": 0.5}, CUES, blk, 24))
        self.assertIsNone(A.validate({"start_cue": "x"}, CUES, {"start": START}, 24))
        self.assertEqual(A.validate({"start_cue": T0, "end_cue": T0 + 2}, CUES, blk, 24), (T0, T0 + 2))
        answers = [gem_ok(5000, 5002), gem_ok(T0 + 2, T0), gem_ok(10, 12, conf=0.4),
                   (200, json.dumps({"candidates": [{"content": {"parts": [{"text": "sorry, no idea"}]}}]}))]
        rec = Recorder(lambda prov, url, body, h, n: answers[n - 1] if n <= 3 else gem_ok(T0, T0 + 2))
        hit = A.find_span(START, END, CUES, 24, env=ENV, post=rec)
        self.assertEqual((hit["a1"], hit["b2"]), (T0, T0 + 2))
        A.reset()
        rec = Recorder(lambda prov, url, body, h, n: answers[(n - 1) % len(answers)])
        self.assertIsNone(A.find_span(START, END, CUES, 24, env=ENV, post=rec))
        # Per-(provider, model) cap: all providers (gemini, groq, openrouter) are tried, none exceeding MAX_ANSWERS per model
        self.assertEqual({c[0] for c in rec.calls}, {"gemini", "groq", "openrouter"})
        from collections import Counter
        by_pm = Counter((c[0], (c[2].get("model") if isinstance(c[2], dict) else None) or c[1]) for c in rec.calls)
        self.assertTrue(all(v <= A.MAX_ANSWERS for v in by_pm.values()))

    def test_confident_match_trusted_when_plan_misquotes_the_line(self):
        wrong_plan = {"start": "Scribble your title on this paper", "end": "Right, the entire secret pal"}
        self.assertIsNone(A.validate({"start_cue": T0, "end_cue": T0 + 2, "confidence": 0.3}, CUES, wrong_plan, 24))
        self.assertEqual(A.validate({"start_cue": T0, "end_cue": T0 + 2, "confidence": 0.9}, CUES, wrong_plan, 24), (T0, T0 + 2))
        self.assertIsNone(A.validate({"start_cue": T0, "end_cue": T0 + 40, "confidence": 1}, CUES, wrong_plan, 24))  # sanity stays
        rec = Recorder(lambda prov, url, body, h, n: gem_ok(T0, T0 + 2, conf=0.95))
        hit = A.find_span(wrong_plan["start"], wrong_plan["end"], CUES, 24, env=ENV, post=rec)
        self.assertEqual((hit["a1"], hit["b2"]), (T0, T0 + 2))
        self.assertEqual(hit["start_text"], CUES[T0][2])

    def test_rescue_picks_one_strong_scene_when_quote_is_not_in_the_film(self):
        R0 = 500
        cues = list(CUES)
        rec = Recorder(lambda prov, url, body, h, n: gem_ok(5, 8) if n == 1 else (gem_ok(T0, T0 + 3) if n == 2 else gem_ok(R0, R0 + 3)))
        hit = A.rescue_span(cues, 24, mood="dark", hint="a line that does not exist", avoid=[(T0, T0 + 3)], env=ENV, post=rec)
        self.assertEqual((hit["a1"], hit["b2"], hit["rescue"]), (R0, R0 + 3, True))      # opening cues + used scene refused
        self.assertTrue(A.RESCUE_MIN <= hit["en"] - hit["st"] <= A.RESCUE_MAX)
        self.assertEqual({c[0] for c in rec.calls}, {"gemini"})
        A.reset()
        too_long = Recorder(lambda prov, url, body, h, n: gem_ok(R0, R0 + 9))          # 48 s pick -> trimmed at a cue end
        cut = A.rescue_span(cues, 24, env=ENV, post=too_long)
        self.assertEqual((cut["a1"], cut["b2"]), (R0, R0 + 4))
        self.assertLessEqual(cut["en"] - cut["st"], A.RESCUE_MAX)
        A.reset()
        too_short = Recorder(lambda prov, url, body, h, n: gem_ok(R0, R0 + 1))
        self.assertIsNone(A.rescue_span(cues, 24, env=ENV, post=too_short))
        self.assertIsNone(A.rescue_span([], 24, env=ENV, post=too_long))
        self.assertIsNone(A.rescue_span(cues, 24, env={"GROQ_API_KEY": "q"}, post=too_long))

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

    def test_rescue_wired_before_a_block_fails(self):
        src = open(B.__file__).read()
        i = src.index("m_r = ai_rescue(srcs[k], Ls, s, cap, plan, used_cues_ if Ls else [], ap=ap)")
        self.assertLess(i, src.index('q.update({"status": "FAILED", "why": "planned_lines_not_found",'))
        A.find_span = lambda *a, **k: None
        hit = {"a1": T0, "b2": T0 + 2, "st": 0, "en": 0, "provider": "gemini", "rescue": True}
        old = A.rescue_span
        A.rescue_span = lambda *a, **k: hit
        B.match_block = lambda src, L, a, b, ap, pad, cap: {"st": ap, "en": ap + 16, "verified": True, "method": "subtitle+vocals",
                                                             "ws": [], "caption": [], "matched": "", "heard": ""}
        try:
            m = B.ai_rescue("x.mp4", CUES, DLG_PLAN["scenes"][0], 24, DLG_PLAN, [])
            self.assertTrue(m["ai"]["rescue"])
            self.assertEqual(m["ai"]["start_text"], CUES[T0][2])
            self.assertIsNone(B.ai_rescue("x.mp4", CUES, DLG_PLAN["scenes"][0], 24, {"exact_cuts": [1], "scenes": []}, []))
        finally:
            A.rescue_span = old

    def test_ai_block_falls_back_to_whisper_cues_when_sub_disagrees_with_dub_audio(self):
        dub_cues = [
            (595.0, 599.0, "Put your signature on this paper right now."),
            (600.0, 604.0, "I do not carry a pen with me."),
            (605.0, 609.0, "Precisely. That is the entire trick, pal."),
        ]
        seen_calls = []
        old_wc, old_tm = B.whisper_cues, B.transcript_match
        B.whisper_cues = lambda src, center, rad, **kw: dub_cues if abs(center - CUES[T0][0]) < 1.0 else []
        B.transcript_match = lambda *a, **k: None
        def fs(st_txt, en_txt, cues, cap, **kw):
            seen_calls.append(cues is dub_cues)
            if cues is dub_cues:
                return {"a1": 0, "b2": 2, "st": dub_cues[0][0], "en": dub_cues[2][1], "provider": "gemini", "montage_sec": []}
            return {"a1": T0, "b2": T0 + 2, "st": CUES[T0][0], "en": CUES[T0 + 2][1], "provider": "gemini", "montage_sec": []}
        A.find_span = fs
        A.find_dialogue_in_subtitles = fs
        def mb(src, sub, st_txt, en_txt, ap, pad, cap):
            if sub == dub_cues:
                return {"st": 594.8, "en": 609.35, "verified": True, "method": "subtitle+vocals",
                        "ws": [], "caption": [], "matched": "", "heard": ""}
            return {"verified": False, "unverified": True, "method": "subtitle_only", "st": ap}
        B.match_block = mb
        try:
            m = B.ai_block("x.mp4", CUES, DLG_PLAN["scenes"][0], 600.0, 24, DLG_PLAN)
            self.assertIsNotNone(m)
            self.assertEqual(m["ai"]["origin"], "whisper")
            self.assertEqual(seen_calls, [False, True])
            self.assertEqual(m["ai"]["start_text"], dub_cues[0][2])
        finally:
            B.whisper_cues, B.transcript_match = old_wc, old_tm
            A.find_dialogue_in_subtitles = self._fs

    def test_ai_rescue_falls_back_to_whisper_cues_when_sub_rescue_fails_audio(self):
        dub_cues = [
            (500.0, 505.0, "Never back down when the storm arrives."),
            (505.5, 511.0, "Stand your ground and keep moving forward."),
            (511.5, 517.0, "That is how you survive the night."),
        ]
        old_wc, old_rs, old_tm = B.whisper_cues, A.rescue_span, B.transcript_match
        B.whisper_cues = lambda src, center, rad, **kw: dub_cues
        B.transcript_match = lambda *a, **k: None
        calls = []
        def rs(cues, cap, **kw):
            calls.append((cues is dub_cues, list(kw.get("avoid") or [])))
            if cues is dub_cues:
                return {"a1": 0, "b2": 2, "st": dub_cues[0][0], "en": dub_cues[2][1], "provider": "gemini", "rescue": True}
            return {"a1": T0, "b2": T0 + 2, "st": CUES[T0][0], "en": CUES[T0 + 2][1], "provider": "gemini", "rescue": True}
        A.rescue_span = rs
        def mb(src, sub, st_txt, en_txt, ap, pad, cap):
            if sub == dub_cues:
                return {"st": 499.8, "en": 517.35, "verified": True, "method": "subtitle+vocals",
                        "ws": [], "caption": [], "matched": "", "heard": ""}
            return {"verified": False, "unverified": True, "method": "subtitle_only", "st": ap}
        B.match_block = mb
        try:
            m = B.ai_rescue("x.mp4", CUES, DLG_PLAN["scenes"][0], 24, DLG_PLAN, [(10, 12)], ap=600.0)
            self.assertIsNotNone(m)
            self.assertTrue(m["ai"]["rescue"])
            self.assertEqual(m["ai"]["origin"], "whisper")
            self.assertEqual([c[0] for c in calls], [False, True])
        finally:
            B.whisper_cues, A.rescue_span, B.transcript_match = old_wc, old_rs, old_tm

    def test_ai_verify_strips_sdh_brackets_and_handles_short_boundary_cue(self):
        cues = [
            (10.0, 11.0, "[sighs] Wait."),
            (11.2, 16.0, "You never listened to a single word I said."),
            (16.2, 20.0, "(laughs) Now watch closely."),
        ]
        seen = []
        old_tm = B.transcript_match
        B.transcript_match = lambda *a, **k: None
        def mb(src, sub, st_txt, en_txt, ap, pad, cap):
            seen.append((st_txt, en_txt))
            if len(seen) == 1:
                return {"verified": False, "unverified": True, "method": "subtitle_only", "st": ap}
            return {"st": 9.8, "en": 20.35, "verified": True, "method": "subtitle+vocals",
                    "ws": [], "caption": [], "matched": "", "heard": ""}
        B.match_block = mb
        try:
            hit = {"a1": 0, "b2": 2, "st": 10.0, "en": 20.0, "provider": "gemini"}
            m = B.ai_verify("x.mp4", cues, DLG_PLAN["scenes"][0], hit, 24)
            self.assertIsNotNone(m)
            self.assertEqual(seen[0], ("Wait.", "Now watch closely."))
            self.assertEqual(seen[1], ("Wait. You never listened to a single word I said.", "Now watch closely."))
        finally:
            B.transcript_match = old_tm

    def test_build_tries_ai_first_then_local_matcher(self):
        src = open(B.__file__).read()
        self.assertIn("m = ai_block(srcs[k], Ls, s, ap, cap, plan) or \\", src)

    def test_workflow_passes_all_key_slots(self):
        y = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        for n in ["GEMINI_API_KEY"] + [f"GEMINI_API_KEY_{i}" for i in range(2, 16)] + \
                 ["GROQ_API_KEY", "GROQ_API_KEY_2", "OPENROUTER_API_KEY", "OPENROUTER_API_KEY_2", "OPENROUTER_API_KEY_3"]:
            self.assertIn(n + ": " + chr(36) + "{{ secrets." + n + " }}", y)


# ---------------- vision shot check ----------------
import tempfile  # noqa: E402


def jpgs(d, n, size=(640, 360)):
    from PIL import Image
    out = []
    for i in range(n):
        p = os.path.join(d, f"f{i}.jpg")
        Image.new("RGB", size, (20 * i % 255, 90, 160)).save(p, "JPEG")
        out.append((i, p))
    return out


def vis_ok(reject, ranked):
    txt = json.dumps({"reject": reject, "ranked": ranked})
    return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": txt}]}}]})


class HeaderRecorder:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def __call__(self, url, body, headers):
        self.calls.append((headers.get("x-goog-api-key"), url.split("/models/")[1].split(":")[0], body))
        return self.answer(len(self.calls), url, body)


class Vision(unittest.TestCase):
    def setUp(self):
        A.reset()
        self.d = tempfile.mkdtemp()

    def test_contact_sheet_is_one_small_labelled_jpeg(self):
        out = A.make_contact_sheet(jpgs(self.d, 16), os.path.join(self.d, "s.jpg"))
        from PIL import Image
        im = Image.open(out)
        self.assertEqual(im.format, "JPEG")
        self.assertEqual(im.size, (4 * 320, 4 * 180))
        self.assertLess(os.path.getsize(out), 250 * 1024)
        r_, g_, b_ = im.getpixel((10, 10))
        self.assertTrue(r_ > 220 and g_ > 180 and b_ < 80)                  # yellow #n tag drawn on the tile

    def test_ref_tile_is_first_blue_and_not_a_candidate(self):
        from PIL import Image
        ref = os.path.join(self.d, "ref.jpg"); Image.new("RGB", (640, 360), (200, 30, 30)).save(ref, "JPEG")
        out = A.make_contact_sheet(jpgs(self.d, 3), os.path.join(self.d, "s.jpg"), ref_frame=ref)
        im = Image.open(out).convert("RGB")
        self.assertEqual(im.size, (4 * 320, 180))                            # REF + 3 candidates in one row
        r_, g_, b_ = im.getpixel((10, 10))
        self.assertTrue(b_ > 200 and r_ < 80)                                 # blue REF tag on the first tile
        r2, g2, b2 = im.getpixel((320 + 10, 10))
        self.assertTrue(r2 > 220 and g2 > 180 and b2 < 80)                    # candidates keep yellow #n tags
        plain = A.make_contact_sheet(jpgs(self.d, 3), os.path.join(self.d, "p.jpg"), ref_frame=os.path.join(self.d, "nope.jpg"))
        self.assertEqual(Image.open(plain).size, (3 * 320, 180))              # missing ref -> no REF tile

    def test_ref_in_prompt_and_answer_never_returns_ref(self):
        from PIL import Image
        ref = os.path.join(self.d, "ref.jpg"); Image.new("RGB", (640, 360), (200, 30, 30)).save(ref, "JPEG")
        rec = HeaderRecorder(lambda n, url, body: vis_ok(["REF", "#2"], ["REF", 1, "#ref", 0]))
        res = A.vet_candidate_clips_with_vision(jpgs(self.d, 4), "", env=ENV, post=rec, ref_frame=ref)
        self.assertEqual(len(rec.calls), 1)
        self.assertEqual(res["reject"], [2])
        self.assertEqual(res["ranked"], [1, 0, 3])                            # REF never a candidate in any list
        txt = rec.calls[0][2]["contents"][0]["parts"][0]["text"]
        self.assertIn("REF", txt); self.assertIn("MAIN character", txt); self.assertIn("Never put REF", txt)
        rec2 = HeaderRecorder(lambda n, url, body: vis_ok([], [0]))
        A.vet_candidate_clips_with_vision(jpgs(self.d, 3), "", env=ENV, post=rec2)
        self.assertNotIn("REF", rec2.calls[0][2]["contents"][0]["parts"][0]["text"])   # scene-only: no REF wording

    def test_prompt_rejects_mundane_empty_broll_and_keeps_plan_shots(self):
        txt = A.vision_prompt([0, 1], "x")
        for w in ("running water", "faucet", "sink", "rain", "walls", "doors", "ceilings", "empty rooms", "furniture",
                  "B-roll", "credits", "title card", "logo", "burned-in", "blurry", "close-up"):
            self.assertIn(w, txt)
        self.assertIn("reject ONLY genuinely bad", txt)

    def test_one_call_rejects_credits_text_closeups_and_keeps_ranked_clean_picks(self):
        rec = HeaderRecorder(lambda n, url, body: vis_ok(["#1", 3, 3, 42], [5, 1, 0, "x", 5]))
        res = A.vet_candidate_clips_with_vision(jpgs(self.d, 6), "dark heist montage", env=ENV, post=rec)
        self.assertEqual(len(rec.calls), 1)                                  # ONE vision call for the whole video
        self.assertEqual(res["reject"], [1, 3])
        self.assertEqual(res["ranked"], [5, 0, 2, 4])                        # rejected never ranked, no repeats
        parts = rec.calls[0][2]["contents"][0]["parts"]
        self.assertEqual(parts[1]["inline_data"]["mime_type"], "image/jpeg")
        self.assertIn("credits", parts[0]["text"]); self.assertIn("close-up", parts[0]["text"])
        self.assertIsNone(A.parse_vision({"reject": "all"}, [0, 1]))
        self.assertIsNone(A.parse_vision({"reject": [], "ranked": []}, [0, 1]))

    def test_key_then_model_rotation_order_for_text_and_vision(self):
        env = {"GEMINI_API_KEY": "g1", "GEMINI_API_KEY_2": "g2", "GEMINI_API_KEY_15": "g15"}
        want = [(k, m) for k in ("g1", "g2", "g15") for m in A.GEMINI_MODELS]
        rec = HeaderRecorder(lambda n, url, body: (429, '{"error": {"status": "RESOURCE_EXHAUSTED"}}'))
        self.assertIsNone(A.vet_candidate_clips_with_vision(jpgs(self.d, 4), "", env=env, post=rec))
        self.assertEqual([(k, m) for k, m, _ in rec.calls], want)
        A.reset()
        rec = HeaderRecorder(lambda n, url, body: (429, "quota exceeded"))
        self.assertIsNone(A.find_span(START, END, CUES, 24, env=env, post=rec))
        self.assertEqual([(k, m) for k, m, _ in rec.calls], want)
        # model 1 out on key 1 -> model 2 on key 1 answers (no jump to key 2)
        A.reset()
        rec = HeaderRecorder(lambda n, url, body: (429, "quota") if n == 1 else vis_ok([0], [1]))
        res = A.vet_candidate_clips_with_vision(jpgs(self.d, 3), "", env=env, post=rec)
        self.assertEqual([(k, m) for k, m, _ in rec.calls], want[:2])
        self.assertEqual((res["key"], res["model"]), (1, A.GEMINI_MODELS[1]))

    def test_all_keys_down_falls_back_quietly(self):
        rec = HeaderRecorder(lambda n, url, body: (503, "overloaded"))
        self.assertIsNone(A.vet_candidate_clips_with_vision(jpgs(self.d, 4), "", env=ENV, post=rec))
        self.assertIsNone(A.vet_candidate_clips_with_vision(jpgs(self.d, 4), "", env={}, post=rec))
        self.assertIsNone(A.vet_candidate_clips_with_vision(jpgs(self.d, 1), "", env=ENV, post=rec))   # nothing to compare


class MontageWiring(unittest.TestCase):
    def setUp(self):
        A.reset()
        self.d = tempfile.mkdtemp()
        self._work, B.WORK = B.WORK, self.d
        self._env = {k: os.environ.get(k) for k in ENV}
        os.environ.update(ENV)
        self.safe = lambda k: (90.0, 6000.0)
        self.free = lambda k, t, d: True
        self.moments = [(0, 1000.0), (0, 2000.0), (0, 3000.0), (0, 4000.0)]

    def tearDown(self):
        B.WORK = self._work
        for k, v in self._env.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v

    def extract(self, src, t, out):
        from PIL import Image
        Image.new("RGB", (320, 180), (90, 90, 90)).save(out, "JPEG"); return out

    def test_rejected_planned_shots_dropped_and_best_extras_fill_in(self):
        seen = {}
        def vet(frames, ctx, sheet_path=None):
            seen["n"] = len(frames)
            return {"reject": [1, 5], "ranked": [7, 4, 0, 2, 3, 6], "model": "m"}
        out = B.vision_vet_moments({}, {0: "x.mp4"}, self.moments, 6, self.safe, self.free, extract=self.extract, vet=vet)
        self.assertEqual(seen["n"], 10)                                       # 6 needed x 1.6 -> 10 candidates (<= 16)
        self.assertEqual(out[:3], [(0, 1000.0), (0, 3000.0), (0, 4000.0)])    # planned order kept, rejected one gone
        self.assertEqual(len(out), 6)
        self.assertEqual(len(set(out)), len(out))                             # never repeats a shot
        self.assertNotIn((0, 2000.0), out)

    def test_ref_frame_from_dialogue_clip_passed_to_vision(self):
        seen = {}
        def ext(src, t, out):
            seen.setdefault("t", []).append(round(t, 1)); return self.extract(src, t, out)
        def vet(frames, ctx, sheet_path=None, ref_frame=None):
            seen["ref"] = ref_frame; seen["n"] = len(frames)
            return {"reject": [], "ranked": list(range(len(frames))), "model": "m"}
        out = B.vision_vet_moments({}, {0: "x.mp4"}, self.moments, 4, self.safe, self.free, extract=ext, vet=vet,
                                   ref=(0, 1234.5))
        self.assertTrue(seen["ref"] and seen["ref"].endswith("vv_ref.jpg"))
        self.assertIn(1234.5, seen["t"])
        self.assertEqual(out[:4], self.moments)                               # plan's own shots kept when they pass
        self.assertFalse(os.path.exists(os.path.join(self.d, "vv_ref.jpg")))  # temp frame cleaned up
        seen.clear()
        B.vision_vet_moments({}, {0: "x.mp4"}, self.moments, 4, self.safe, self.free, extract=ext, vet=vet)
        self.assertIsNone(seen["ref"])                                        # no dialogue clip -> no REF

    def test_build_passes_ref_only_with_dialogue(self):
        src = open(B.__file__).read()
        self.assertIn("if clips and not music_only:", src)
        self.assertIn("_safe, _free, explicit, ref=_ref)", src)

    def test_explicit_scene_only_plan_swaps_only_rejected_shot(self):
        vet = lambda frames, ctx, sheet_path=None: {"reject": [2], "ranked": [5, 0, 1, 3, 4], "model": "m"}
        out = B.vision_vet_moments({}, {0: "x.mp4"}, self.moments, 4, self.safe, self.free, explicit=True,
                                   extract=self.extract, vet=vet)
        self.assertEqual(len(out), 4)
        self.assertEqual([out[0], out[1], out[3]], [self.moments[0], self.moments[1], self.moments[3]])
        self.assertNotEqual(out[2], self.moments[2])

    def test_exact_copy_no_keys_or_failure_keep_plan_untouched(self):
        boom = lambda *a, **k: self.fail("vision must not run")
        self.assertEqual(B.vision_vet_moments({"exact_cuts": [{"t": 1}]}, {0: "x"}, self.moments, 6, self.safe, self.free,
                                              extract=boom, vet=boom), self.moments)
        out = B.vision_vet_moments({}, {0: "x.mp4"}, self.moments, 6, self.safe, self.free, extract=self.extract,
                                   vet=lambda *a, **k: None)
        self.assertEqual(out, self.moments)
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("GEMINI_API_KEY")}
        try:
            self.assertEqual(B.vision_vet_moments({}, {0: "x"}, self.moments, 6, self.safe, self.free, extract=boom, vet=boom),
                             self.moments)
        finally:
            os.environ.update(saved)

    def test_build_calls_vision_before_montage_shots(self):
        src = open(B.__file__).read()
        i = src.index("moments = vision_vet_moments(plan, srcs, moments,")
        self.assertLess(src.index('if not moments: moments = [(c[0], c[2]["st"]) for c in clips]'), i)
        self.assertLess(i, src.index("for j in range(len(grid) - 1):"))


if __name__ == "__main__":
    unittest.main()
