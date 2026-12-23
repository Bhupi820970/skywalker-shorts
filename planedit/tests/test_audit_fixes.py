"""Regression tests for Skywalker audit fixes (circuit breaker, cap retry, AI backoff, beat grid, captions, preflight, v2 validation)."""
import asyncio
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "userbot"))


class FetchCircuitBreakerAndVaultOnly(unittest.TestCase):
    def setUp(self):
        import fetch as F
        self.F = F
        F._DEAD_BOTS.clear()
        if os.path.exists("dead_bots.json"):
            os.remove("dead_bots.json")

    def tearDown(self):
        self.F._DEAD_BOTS.clear()
        if os.path.exists("dead_bots.json"):
            os.remove("dead_bots.json")

    def test_two_consecutive_noreply_marks_bot_dead(self):
        F = self.F
        calls = []

        async def fake_resolve(c, bname, state):
            return object()

        async def fake_ask(c, bot, q, plan, ep, state, loose):
            calls.append(q)
            state["_last_noreply"] = True
            return None

        async def fake_sleep(_):
            return None

        plan = {"title": "Sample Movie", "year": 2020, "content_type": "movie"}
        state = {"dms": 0}
        with mock.patch.object(F, "_resolve_bot", fake_resolve),              mock.patch.object(F, "ask_bot", fake_ask),              mock.patch.object(F.asyncio, "sleep", fake_sleep),              mock.patch.object(F, "query_variants", lambda p, e: ["q1", "q2", "q3", "q4"]):
            res = asyncio.run(F._from_one_bot(None, None, plan, None, state, "bot_a"))
            self.assertIsNone(res)
            self.assertEqual(len(calls), 2)
            self.assertIn("bot_a", F._DEAD_BOTS)
            # Second call skips dead bot immediately without asking again
            res2 = asyncio.run(F._from_one_bot(None, None, plan, None, state, "bot_a"))
            self.assertIsNone(res2)
            self.assertEqual(len(calls), 2)

    def test_vault_only_skips_bot_immediately(self):
        F = self.F
        plan = {"title": "Sample Movie", "year": 2020, "content_type": "movie"}
        state = {"dms": 0}
        with mock.patch.dict(os.environ, {"VAULT_ONLY": "1"}):
            res = asyncio.run(F.from_bot(None, None, plan, None, state))
        self.assertIsNone(res)
        self.assertTrue(state.get("_hit_cap"))

    def test_cap_day_in_state_skips_bot_immediately(self):
        F = self.F
        plan = {"title": "Sample Movie", "year": 2020, "content_type": "movie"}
        state = {"dms": 0, "cap_day": datetime.date.today().isoformat()}
        res = asyncio.run(F.from_bot(None, None, plan, None, state))
        self.assertIsNone(res)
        self.assertTrue(state.get("_hit_cap"))


class QueueCapRetryAndTimeout(unittest.TestCase):
    def test_why_msg_has_hsub_and_timeout(self):
        import plan_queue as PQ
        self.assertIn("hsub", PQ.WHY_MSG)
        self.assertIn("timeout", PQ.WHY_MSG)

    def test_cap_after_render_fail_returns_render_reason(self):
        import plan_queue as PQ
        plan = {"title": "Sample Movie", "year": 2020, "content_type": "movie"}
        step_calls = [0]

        def fake_step(script, env, n):
            step_calls[0] += 1
            if step_calls[0] == 1:
                open(os.path.join(PQ.ROOT, "render_blob.txt"), "w").write("blob")
                return 0, False, False
            if step_calls[0] == 2:
                open(os.path.join(PQ.ROOT, "fail_code.txt"), "w").write("dlg")
                return 1, False, False
            # Alternate-file fetch hits daily bot cap
            return 1, False, True

        with mock.patch.object(PQ, "step", fake_step), mock.patch.object(PQ, "cleanup", lambda: None):
            ok, why, auth, cap = PQ.process(plan, "fid1", 1)
        for fn in ("render_blob.txt", "fail_code.txt", "plan.json"):
            p = os.path.join(PQ.ROOT, fn)
            if os.path.exists(p):
                os.remove(p)
        self.assertFalse(ok)
        self.assertEqual(why, "dlg")
        self.assertTrue(cap)

    def test_in_vault_index(self):
        import plan_queue as PQ
        st = {"vault_index": {"sample movie|2020|": 101}}
        self.assertTrue(PQ._in_vault_index(st, {"title": "Sample Movie", "year": 2020, "content_type": "movie"}))
        self.assertFalse(PQ._in_vault_index(st, {"title": "Other Movie", "year": 2021, "content_type": "movie"}))


class AITransientBackoff(unittest.TestCase):
    def setUp(self):
        import ai_scene_finder as A
        self.A = A
        A.reset()

    def test_503_uses_cooldown_not_permanent_dead(self):
        A = self.A
        with self.assertRaises(A.TransientError):
            A._classify(503, "Service Unavailable")
        tag = ("gemini", 1, A.GEMINI_MODELS[0])
        A._mark_transient(tag)
        self.assertNotIn(tag, A._DEAD)
        self.assertTrue(A._is_dead(*tag))
        # Once cooldown expires, model is usable again
        A._COOLDOWN[tag] = 0.0
        self.assertFalse(A._is_dead(*tag))


class CaptionsPreflightAndV2(unittest.TestCase):
    def test_kw_caps_ass_c_and_style_pad_and_per_clip_phrase(self):
        import kw_caps as KW
        self.assertTrue(KW.ass_c("#FFC300").endswith("&"))
        self.assertLess(KW._style_pad("minimal_pro", 1.0), KW._style_pad("current", 1.0))
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "c.ass")
            words = [
                {"t0": 1.0, "t1": 1.3, "word": "FIRST", "phrase": False},
                {"t0": 1.4, "t1": 1.7, "word": "SECOND", "phrase": False},
                {"t0": 4.0, "t1": 4.4, "word": "THIRD", "phrase": True},
                {"t0": 4.5, "t1": 4.9, "word": "FOURTH", "phrase": True},
            ]
            KW.build(words, out, (0, 1000, 2160, 1080), (0, 1080), lambda t: [], phrase_mode=False)
            lines = [l for l in open(out).read().splitlines() if l.startswith("Dialogue:")]
            # Normal chunk has 2 word-by-word states; phrase chunk has 1 combined state -> 3 lines total
            self.assertEqual(len(lines), 3)

    def test_preflight_expands_tiny_boundary_cues(self):
        import preflight as PF
        cues = [
            (10.0, 10.8, "Wait."),
            (11.0, 14.0, "You never listened to a single word."),
            (14.5, 17.0, "Now watch what happens next."),
            (17.2, 18.0, "Go."),
        ]
        scene = {"dialogue_start_text": "Hold on you never heard me", "dialogue_end_text": "look closely right now", "approx_time": "00:00:10"}
        res = PF.check_scene(scene, cues, finder=lambda *a, **k: {"a1": 0, "b2": 3, "st": 10.0, "start_text": "Wait.", "end_text": "Go."})
        self.assertEqual(res, "ai")
        self.assertGreaterEqual(len(scene["dialogue_start_text"].split()), 4)
        self.assertGreaterEqual(len(scene["dialogue_end_text"].split()), 4)

    def test_plan_tools_validates_raw_v2_with_v_field(self):
        import plan_tools as PT
        import jsonschema
        bad_raw = {"v": 2, "timeline": [{"order": 1, "type": "dialogue_clip"}]}
        with self.assertRaises(jsonschema.ValidationError):
            PT.validate(bad_raw)

    def test_build2_wiring_checks(self):
        src = open(os.path.join(ROOT, "scripts", "build2.py")).read()
        self.assertIn("all_beats = [b - s0 for b in beats]", src)
        self.assertIn("if not _es:\n                try: caps = snap_onsets", src)
        self.assertIn("_best_action_ts(srcs[k], t, d_j, only_hint=True)", src)
        self.assertIn('\n            q.update({"heard": m["heard"], "at": round(at, 2)})', src)
        self.assertIn("SPEECH_OVER_MUSIC_DB = 5.0", src)


if __name__ == "__main__":
    unittest.main()
