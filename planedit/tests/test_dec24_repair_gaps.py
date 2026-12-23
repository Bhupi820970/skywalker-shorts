"""BiBi Dec 24: uncertain position picks go to Gemini, offset pieces are audio-confirmed, failed caption
re-timing never keeps the old out-of-sync captions."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build2 as B          # noqa: E402

PLAN = {"scenes": [{"dialogue_start_text": "we should leave before dark", "dialogue_end_text": "fine, pack the car",
                    "approx_time": "00:10:00"}]}
SUBS = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
        (604.0, 606.0, "fine, pack the car"), (5400.0, 5404.0, "directed by someone")]


def _cuts(*rows):
    return [{"kind": k, "st": a, "en": b, "own_line": ""} for k, a, b in rows]


def _spans(cuts, caps):
    out, at = [], 0.0
    for i, c in enumerate(cuts):
        d = c["en"] - c["st"]
        out.append(("main", c["st"], d, d, at, c["kind"], caps[i]))
        at += d
    return out


class PositionPick(unittest.TestCase):
    def _case(self):
        cuts = _cuts(("dialogue", 597.8, 600.6), ("dialogue", 5400.0, 5402.3))
        caps = [[(0.1, 0.5, "we"), (0.5, 1.0, "should"), (1.0, 1.5, "leave")], [(0.1, 0.5, "directed")]]
        return cuts, _spans(cuts, caps)

    def test_unconfirmed_position_pick_asks_gemini(self):
        cuts, spans = self._case()
        seen = []

        def gem(items, scenes):
            seen.extend(items)
            return {"C1": {"scene": 0, "line": "fine, pack the car"}}
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS, gemini_fn=gem)
        # two scene lines are possible after the good cut: no AI pick is trusted without the file confirming it
        self.assertEqual(res[1]["src"], "unconfirmed")

    def test_unconfirmed_pick_not_kept_when_gemini_silent(self):
        cuts, spans = self._case()
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS, gemini_fn=lambda i, s: None)
        self.assertEqual(res[1]["src"], "unconfirmed")
        self.assertEqual(res[1]["text"], "")

    def test_ai_pick_among_several_possible_lines_not_used(self):
        cuts, spans = self._case()
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS,
                                        gemini_fn=lambda i, s: {"C1": {"scene": 0, "line": "fine, pack the car"}})
        self.assertEqual(res[1]["src"], "unconfirmed")
        self.assertEqual(res[1]["text"], "")

    def test_whisper_of_cut_audio_confirms_line_without_any_ai(self):
        cuts, spans = self._case()
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS, gemini_fn=None,
                                        heard_fn=lambda i: "fine, pack the car" if i == 1 else "")
        self.assertEqual(res[1]["src"], "whisper")
        self.assertEqual(res[1]["text"], "fine, pack the car")

    def test_whisper_hearing_credits_does_not_confirm(self):
        cuts, spans = self._case()
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS, heard_fn=lambda i: "directed by someone")
        self.assertEqual(res[1]["text"], "")

    def test_unconfirmed_line_places_nothing(self):
        db = {"k": 0, "src_t": 5400.0, "text": "", "piece_off": 0.0}
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            self.assertIsNone(B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: SUBS, [], 2.0,
                                                            audio_check=lambda *a: True))

    def test_pick_confirmed_by_source_subtitles_not_asked(self):
        cuts, spans = self._case()
        cuts[1]["st"], cuts[1]["en"] = 601.0, 603.3       # source time sits on the planned line itself
        spans = _spans(cuts, [[(0.1, 0.5, "we"), (0.5, 1.0, "should")], [(0.1, 0.5, "directed")]])
        asked = []
        res = B.exact_cut_planned_lines(cuts, spans, PLAN, lambda k: SUBS,
                                        gemini_fn=lambda i, s: asked.append(i) or None)
        self.assertEqual(res[1]["src"], "plan_neighbours")
        self.assertIn("then drive", res[1]["text"])
        self.assertFalse(res[1].get("uncertain"))
        self.assertEqual(asked, [])

    def test_confirm_rejects_credit_subtitles(self):
        self.assertFalse(B._confirm_pick_by_source([{"st": 5400.0, "en": 5402.0}], [], 0, 0, SUBS, SUBS,
                                                   "then drive all night"))
        self.assertTrue(B._confirm_pick_by_source([{"st": 601.0, "en": 603.0}], [], 0, 0, SUBS, SUBS,
                                                  "then drive all night"))


class OffsetPieceConfirm(unittest.TestCase):
    L = [(100.0, 102.0, "planned opening line here"), (106.0, 108.0, "and the later line spoken"),
         (800.0, 802.0, "planned opening line here"), (803.0, 805.0, "a different line entirely"),
         (806.0, 808.0, "and the later line spoken")]

    def test_piece_line_read_from_source_subtitles(self):
        db = {"k": 0, "src_t": 105.8, "text": "planned opening line here", "piece_off": 6.0}
        self.assertEqual(B.piece_line_from_offset(db, {0: "s"}, lambda k: self.L), "and the later line spoken")

    def test_offset_piece_must_pass_audio_check(self):
        db = {"k": 0, "src_t": 105.8, "text": "planned opening line here", "piece_off": 6.0, "beat_caps": "directed by"}
        checked = []

        def audio(k, t, d):
            checked.append((round(t, 2), d.get("_probe_text")))
            return False
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 3.0, audio_check=audio,
                                                piece_line_fn=B.piece_line_of)
        self.assertIsNone(got)
        self.assertTrue(checked)
        self.assertEqual(checked[0][1], "and the later line spoken")

    def test_offset_piece_takes_next_candidate_when_first_fails(self):
        L = self.L + [(900.0, 902.0, "planned opening line here"), (906.0, 908.0, "and the later line spoken")]
        db = {"k": 0, "src_t": 105.8, "text": "planned opening line here", "piece_off": 6.0, "beat_caps": "directed by"}
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: L, [], 3.0,
                                                audio_check=lambda k, t, d: t > 850, piece_line_fn=B.piece_line_of)
        self.assertAlmostEqual(got[1], 905.85, places=1)

    def test_unknown_piece_line_not_placed_by_offset(self):
        L = [(100.0, 102.0, "planned opening line here")]
        db = {"k": 0, "src_t": 3000.0, "text": "planned opening line here", "piece_off": 6.0, "beat_caps": "directed by"}
        with mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            self.assertIsNone(B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: L, [], 3.0,
                                                            audio_check=lambda *a: True, piece_line_fn=B.piece_line_of))

    def test_audio_checks_no_longer_skip_offset_pieces(self):
        import inspect
        self.assertNotIn("placed by offset", inspect.getsource(B))


SAFE = lambda k: (0.0, 5000.0)
SLEN = lambda s: 6000.0


class CaptionFailureTriesNext(unittest.TestCase):
    def _run(self, caps_fn, cands):
        db = {"k": 0, "src_t": 100.0, "t0": 0.0, "t1": 4.0}
        state = {"bad": True}
        recuts = []

        def drecut(db_, nk, nt):
            recuts.append(nt); db_["src_t"] = nt

        def rerender():
            state["bad"] = False
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda p, t0, t1, box, src_t=None, safe=None: state["bad"]):
            out = B.guard_final_footage("x.mp4", {}, {0: "s"}, [db], [], None, [], SAFE, SLEN, None,
                                        lambda *a: None, rerender, dlg_recut_fn=drecut,
                                        dlg_find_fn=lambda db_, d: cands, dlg_caps_fn=caps_fn)
        return recuts, db, out

    def test_failed_captions_skip_to_next_candidate(self):
        recuts, db, out = self._run(lambda db, k, t, d: (t > 850, [(0.1, 0.4, "hi")]), [(0, 812.0), (0, 905.0)])
        self.assertEqual(recuts, [905.0])
        self.assertEqual(db["_repair_caps"], [(0.1, 0.4, "hi")])

    def test_all_caption_failures_fail_the_edit(self):
        db = {"k": 0, "src_t": 100.0, "t0": 0.0, "t1": 4.0}
        recuts = []
        with mock.patch.object(B, "guard_vision_labels", lambda *a, **k: None), \
             mock.patch.object(B, "beat_is_bad", lambda *a, **k: True):
            with self.assertRaises(RuntimeError):
                B.guard_final_footage("x.mp4", {}, {0: "s"}, [db], [], None, [], SAFE, SLEN, None,
                                      lambda *a: None, lambda: None, dlg_recut_fn=lambda *a: recuts.append(a),
                                      dlg_find_fn=lambda db_, d: [(0, 812.0)],
                                      dlg_caps_fn=lambda *a: (False, None))
        self.assertEqual(recuts, [])


class RepairCaptionTiming(unittest.TestCase):
    def test_retry_then_ok(self):
        calls = {"n": 0}

        def rt(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return [(0.2, 0.5, "hello")]
        with mock.patch.object(B, "retime_captions_for_span", rt), \
             mock.patch.object(B, "captions_follow_speech", lambda *a: True):
            ok, caps = B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none")
        self.assertTrue(ok)
        self.assertEqual(calls["n"], 2)

    def test_persistent_failure_not_ok(self):
        with mock.patch.object(B, "retime_captions_for_span", side_effect=RuntimeError("boom")):
            ok, caps = B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none")
        self.assertFalse(ok)

    def test_out_of_sync_captions_rejected_after_gemini(self):
        with mock.patch.object(B, "retime_captions_for_span", lambda *a, **k: [(0.2, 0.5, "hello")]), \
             mock.patch.object(B, "captions_follow_speech", lambda *a: False), \
             mock.patch.object(B, "realign_if_drift", lambda s, a, d, c: (c, None, 0, False, None)), \
             mock.patch.object(B, "gemini_retime_captions", lambda *a, **k: None):
            ok, caps = B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none")
        self.assertFalse(ok)

    def test_gemini_shift_can_rescue(self):
        with mock.patch.object(B, "retime_captions_for_span", lambda *a, **k: [(0.2, 0.5, "hello")]), \
             mock.patch.object(B, "captions_follow_speech", lambda *a: False), \
             mock.patch.object(B, "realign_if_drift", lambda s, a, d, c: (c, None, 0, False, None)), \
             mock.patch.object(B, "gemini_retime_captions", lambda *a, **k: [(0.6, 0.9, "hello")]):
            ok, caps = B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none")
        self.assertTrue(ok)
        self.assertAlmostEqual(caps[0][0], 0.6)

    def test_no_captions_ok_only_when_silent(self):
        with mock.patch.object(B, "retime_captions_for_span", lambda *a, **k: []), \
             mock.patch.object(B, "_span_has_speech", lambda *a: True):
            self.assertFalse(B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none")[0])
        with mock.patch.object(B, "retime_captions_for_span", lambda *a, **k: []), \
             mock.patch.object(B, "_span_has_speech", lambda *a: False):
            self.assertEqual(B.repair_captions_for_candidate("s", 10.0, 3.0, [], "none"), (True, []))

    def test_recuts_raise_instead_of_keeping_old_captions(self):
        import inspect
        self.assertIn("_RepairCapsFailed", inspect.getsource(B.build))
        self.assertIn("_RepairCapsFailed", inspect.getsource(B.build_exact))


if __name__ == "__main__":
    unittest.main()
