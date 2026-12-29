"""BiBi Dec 24: planned dialogue for exact-copy cuts that landed on credits/intro, caption re-timing after repair."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build2 as B          # noqa: E402
import ai_scene_finder as A  # noqa: E402

PLAN = {"scenes": [{"dialogue_start_text": "we should leave before dark", "dialogue_end_text": "then drive all night",
                    "approx_time": "00:10:00"},
                   {"dialogue_start_text": "you never listened to me", "dialogue_end_text": "that is the problem",
                    "approx_time": "00:30:00"}]}
SUBS = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
        (604.0, 606.0, "fine, pack the car"), (1798.0, 1800.0, "you never listened to me"),
        (1801.0, 1803.0, "that is the problem"), (5400.0, 5404.0, "directed by someone")]


def _cuts(*rows):
    return [{"kind": k, "st": a, "en": b, "own_line": o} for k, a, b, o in rows]


def _spans(cuts, caps):
    out, at = [], 0.0
    for i, c in enumerate(cuts):
        d = c["en"] - c["st"]
        out.append(("main", c["st"], d, d, at, c["kind"], caps[i]))
        at += d
    return out


class PlannedLines(unittest.TestCase):
    def test_cut_on_credits_uses_plan_not_credit_captions(self):
        cuts = _cuts(("dialogue", 597.8, 600.6, ""), ("dialogue", 600.6, 606.2, ""), ("dialogue", 5399.5, 5404.0, ""))
        caps = [[(0.1, 0.5, "we"), (0.5, 1.0, "should"), (1.0, 1.5, "leave")],
                [(0.1, 0.5, "then"), (0.5, 1.0, "drive")],
                [(0.1, 0.5, "directed"), (0.5, 1.0, "by"), (1.0, 1.5, "someone")]]
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, caps), PLAN, lambda k: SUBS)
        self.assertEqual(res[0]["src"], "caps")
        self.assertIn("we should leave", res[0]["text"])
        self.assertNotIn("directed", res[2]["text"])
        self.assertTrue(res[2]["text"])
        self.assertEqual(res[2]["scene"], 0)

    def test_neighbour_subtitle_gives_the_line_of_that_cut(self):
        cuts = _cuts(("dialogue", 597.8, 600.6, ""), ("dialogue", 603.9, 606.2, ""), ("montage", 700.0, 702.0, ""))
        caps = [[(0.1, 0.5, "we"), (0.5, 1.0, "should"), (1.0, 1.5, "leave")], [], []]
        cuts[1]["st"], cuts[1]["en"] = 5400.0, 5402.3      # second cut landed on credits, planned spot ~603.9
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, caps), PLAN, lambda k: SUBS)
        self.assertEqual(res[1]["src"], "neighbours")
        self.assertIn("then drive all night", res[1]["text"])
        self.assertIsNone(res[2])

    def test_cut_own_dialogue_field_wins(self):
        cuts = _cuts(("dialogue", 5400.0, 5403.0, "fine, pack the car"))
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, [[(0, 1, "directed")]]), PLAN, lambda k: SUBS)
        self.assertEqual(res[0]["text"], "fine, pack the car")
        self.assertEqual(res[0]["src"], "cut")

    def test_gemini_used_when_only_scene_line_known(self):
        cuts = _cuts(("dialogue", 5400.0, 5403.0, ""))
        seen = {}
        def gem(items, scenes):
            seen["n"] = len(scenes)
            return {"C0": {"scene": 1, "line": "you never listened to me"}}
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, [[(0, 1, "copyright")]]), PLAN, lambda k: SUBS, gemini_fn=gem)
        # lone credits cut, two planned scenes: the file cannot say which scene, so no guessed line is used
        self.assertEqual(res[0]["src"], "unconfirmed")
        self.assertEqual(res[0]["text"], "")

    def test_exact_cuts_keep_own_line(self):
        c = B.exact_cuts_of({"exact_cuts": [{"kind": "dialogue", "start_sec": 1, "end_sec": 3, "lines": ["hello", "there"]}]})
        self.assertEqual(c[0]["own_line"], "hello there")

    def test_timeline_plan_scenes(self):
        sc = B.plan_dialogue_scenes({"timeline": [{"type": "dialogue_clip", "dialogue_start": "a b c", "approx_time": "00:01:00"}]})
        self.assertEqual(sc[0]["start"], "a b c")
        self.assertEqual(sc[0]["approx"], 60.0)


class PieceOffset(unittest.TestCase):
    L = [(100.0, 102.0, "planned opening line here"), (106.0, 108.0, "and the later line spoken"),
         (800.0, 802.0, "planned opening line here"), (806.0, 808.0, "and the later line spoken")]

    def test_later_piece_found_by_its_own_line(self):
        db = {"k": 0, "src_t": 105.8, "text": "planned opening line here", "piece_off": 6.0,
              "beat_caps": "and the later line spoken", "clip_caps": [(0, 1, "planned"), (6, 7, "and")]}
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 3.0,
                                                piece_line_fn=lambda d: "and the later line spoken")
        self.assertAlmostEqual(got[1], 805.85, places=1)

    def test_later_piece_without_own_line_uses_offset(self):
        db = {"k": 0, "src_t": 105.8, "text": "planned opening line here", "piece_off": 6.0, "beat_caps": "directed by"}
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 3.0, piece_line_fn=B.piece_line_of)
        # the piece's planned line is read from the source subtitles (opening + offset) and found directly
        self.assertAlmostEqual(got[1], 805.85, places=1)

    def test_piece_line_rejects_credit_text(self):
        self.assertEqual(B.piece_line_of({"beat_caps": "directed by someone", "text": "planned opening line here"}), "")
        self.assertEqual(B.piece_line_of({"beat_caps": "planned opening line here", "text": "planned opening line here"}),
                         "planned opening line here")


class CaptionRetime(unittest.TestCase):
    def test_swap_replaces_only_that_beat(self):
        words = [{"t0": 0.5, "t1": 0.8, "word": "A"}, {"t0": 5.2, "t1": 5.5, "word": "OLD"},
                 {"t0": 6.0, "t1": 6.4, "word": "OLD2"}, {"t0": 9.0, "t1": 9.3, "word": "B"}]
        n = B.swap_beat_words(words, 5.0, 8.0, [(0.3, 0.6, "new"), (1.2, 1.5, "words")])
        self.assertEqual(n, 2)
        self.assertEqual([w["word"] for w in words], ["A", "NEW", "WORDS", "B"])
        self.assertAlmostEqual(words[1]["t0"], 5.3)
        self.assertAlmostEqual(words[2]["t1"], 6.5)

    def test_retime_uses_new_footage_heard_words(self):
        heard = [(0.4, 0.7, "hello"), (0.8, 1.2, "there")]
        with mock.patch.object(B, "src_words", lambda *a, **k: heard), \
             mock.patch.object(B, "srt_caps_for_cut", lambda *a, **k: None), \
             mock.patch.object(B, "forced_align", side_effect=RuntimeError("no")), \
             mock.patch.object(B, "snap_onsets", lambda c, v: c), \
             mock.patch.object(B, "resync", lambda s, a, d, c: c):
            caps = B.retime_captions_for_span("s", 100.0, 3.0, [], "none")
        self.assertEqual([w for _a, _b, w in caps], ["hello", "there"])
        self.assertAlmostEqual(caps[0][0], 0.4)

    def test_retime_prefers_subtitle_words_timed_by_audio(self):
        heard = [(0.4, 0.7, "helo")]
        with mock.patch.object(B, "src_words", lambda *a, **k: heard), \
             mock.patch.object(B, "srt_caps_for_cut", lambda *a, **k: [(0.42, 0.7, "hello")]), \
             mock.patch.object(B, "forced_align", side_effect=RuntimeError("no")), \
             mock.patch.object(B, "snap_onsets", lambda c, v: c), \
             mock.patch.object(B, "resync", lambda s, a, d, c: c):
            caps = B.retime_captions_for_span("s", 100.0, 3.0, [(100.4, 100.7, "hello")], "embedded")
        self.assertEqual([w for _a, _b, w in caps], ["hello"])

    def test_recuts_retime_captions(self):
        import inspect
        src = inspect.getsource(B.build)
        self.assertIn("_retime_repaired_beat(db, nk, nt, dur_)", src)
        self.assertIn("_rebuild_caps_after_repair", src)
        self.assertIn("_xrebuild_caps_after_repair", inspect.getsource(B.build_exact))


class GeminiLines(unittest.TestCase):
    def test_no_key_none(self):
        with mock.patch.object(A, "keys", lambda env=None: {"gemini": []}):
            self.assertIsNone(A.identify_planned_lines([("C0", {})], [{"start": "x"}]))

    def test_parse_answer(self):
        import json
        ans = {"candidates": [{"content": {"parts": [{"text": json.dumps({"lines": {"C0": {"scene": 0, "line": "pack the car"}}})}]}}]}
        with mock.patch.object(A, "keys", lambda env=None: {"gemini": [("gemini", 0, "k")]}), \
             mock.patch.object(A, "gemini_attempts", lambda env=None: iter([("gemini", 0, "k", "m")])):
            got = A.identify_planned_lines([("C0", {"pos": 1})], [{"start": "x"}], post=lambda *a: (200, json.dumps(ans)))
        self.assertEqual(got["C0"]["line"], "pack the car")


if __name__ == "__main__":
    unittest.main()
