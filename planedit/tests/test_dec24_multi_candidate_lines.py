"""BiBi Dec 24: exact-copy cuts on credits / intro whose planned line has several candidates between the
neighbouring good cuts are settled from the plan and the source timeline (scene start, bounded source position,
scene order), without AI; later pieces of tightened clips use the clip's own caption timeline."""
import os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build2 as B          # noqa: E402

PLAN = {"timeline": [{"type": "dialogue_clip", "dialogue_start": "we should leave before dark",
                      "dialogue_end": "and lock the door", "approx_time": "00:10:00"}]}
SUBS = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
        (604.0, 606.0, "fine, pack the car"), (607.0, 609.0, "and lock the door"),
        (5400.0, 5404.0, "directed by someone")]
PLAN2 = {"timeline": [{"type": "dialogue_clip", "dialogue_start": "we should leave before dark",
                       "dialogue_end": "fine, pack the car", "approx_time": "00:10:00"},
                      {"type": "dialogue_clip", "dialogue_start": "you never listened to me",
                       "dialogue_end": "that is the problem", "approx_time": "00:30:00"}]}
SUBS2 = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
         (604.0, 606.0, "fine, pack the car"), (1798.0, 1800.0, "you never listened to me"),
         (1801.0, 1803.0, "nobody told me anything"), (1804.0, 1806.0, "that is the problem"),
         (5400.0, 5404.0, "directed by someone")]


def W(s):
    return [(0.1 + 0.3 * j, 0.35 + 0.3 * j, w) for j, w in enumerate(s.split())]


def C(st, en, kind="dialogue", own=""):
    return {"kind": kind, "st": st, "en": en, "own_line": own}


def spans(cuts, caps):
    out, at = [], 0.0
    for i, c in enumerate(cuts):
        d = c["en"] - c["st"]
        out.append(("main", c["st"], d, d, at, c["kind"], caps[i]))
        at += d
    return out


G = W("we should leave before dark")
E = W("and lock the door")
CR = W("directed by someone")
CREDITS_ONLY = lambda i: "directed by someone"   # noqa: E731  speech recognition hears only the credits


def no_ai(*_a, **_k):
    raise AssertionError("AI must not be asked")


class MultiCandidateExactCuts(unittest.TestCase):
    def run_lines(self, cuts, caps, plan=PLAN, subs=SUBS, heard=CREDITS_ONLY):
        return B.exact_cut_planned_lines(cuts, spans(cuts, caps), plan, lambda k: subs, gemini_fn=no_ai, heard_fn=heard)

    def test_two_credits_cuts_between_good_cuts_no_ai_whisper_credits(self):
        # original positions 601-604 and 604-607: no skipped footage between the good cuts
        cuts = [C(598, 601), C(5400, 5403), C(5403, 5406), C(607, 609.2)]
        res = self.run_lines(cuts, [G, CR, CR, E])
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[2]["text"], "fine, pack the car")

    def test_long_pause_before_only_possible_line_is_placed(self):
        # 2 s pause between line 1 and line 2, 1.5 s skipped footage: cut 2 still starts on line 2 everywhere in [lo, hi]
        subs = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
                (605.0, 609.0, "fine, pack the car"), (609.2, 611.0, "and lock the door"),
                (5400.0, 5404.0, "directed by someone")]
        cuts = [C(598, 601), C(5400, 5402.5), C(5402.5, 5406.5), C(609, 611.2)]
        res = self.run_lines(cuts, [G, CR, CR, E], subs=subs)
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[2]["text"], "fine, pack the car")

    def test_whisper_on_one_bad_cut_narrows_adjacent_skipped_cut(self):
        # skipped footage between good cuts: Whisper hears line 1 on cut 1 -> narrows cut 2 to line 2 without AI
        cuts = [C(598, 601), C(5400, 5402.5), C(5402.5, 5404.3), C(607, 609.2)]
        res = self.run_lines(cuts, [G, CR, CR, E],
                             heard=lambda i: "then drive all night" if i == 1 else "directed by someone")
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[1]["src"], "whisper")
        self.assertEqual(res[2]["text"], "fine, pack the car")
        self.assertEqual(res[2]["src"], "neighbours")

    def test_own_line_on_bad_cut_narrows_adjacent_skipped_cut(self):
        cuts = [C(598, 601), C(5400, 5402.5, own="then drive all night"), C(5402.5, 5404.3), C(607, 609.2)]
        res = self.run_lines(cuts, [G, CR, CR, E])
        self.assertEqual(res[1]["src"], "cut")
        self.assertEqual(res[2]["text"], "fine, pack the car")
        self.assertEqual(res[2]["src"], "neighbours")

    def test_tail_with_skipped_footage_still_bounds_earlier_bad_cut(self):
        # tail ends 1.0 s before planned end (skipped footage), yet cut 1 cannot start past line 1 without pushing cut 3 past e_end
        cuts = [C(598, 601), C(5400, 5403), C(5403, 5406), C(5406, 5407.0)]
        res = self.run_lines(cuts, [G, CR, CR, CR])
        self.assertEqual(res[1]["text"], "then drive all night")

    def test_next_scene_lone_credits_cut_after_previous_scene_end_gets_opening(self):
        # scene 0 finished its planned ending line; scene 1 has no good cut of its own
        cuts = [C(598, 600.5), C(601, 606), C(5400, 5403)]
        caps = [G, W("then drive all night fine, pack the car"), CR]
        res = self.run_lines(cuts, caps, plan=PLAN2, subs=SUBS2)
        self.assertEqual(res[2]["scene"], 1)
        self.assertEqual(res[2]["text"], "you never listened to me")

    def test_scene_boundary_without_planned_end_when_subtitle_block_finished(self):
        plan_no_end = {"timeline": [{"type": "dialogue_clip", "dialogue_start": "we should leave before dark",
                                     "approx_time": "00:10:00"},
                                    {"type": "dialogue_clip", "dialogue_start": "you never listened to me",
                                     "dialogue_end": "that is the problem", "approx_time": "00:30:00"}]}
        cuts = [C(598, 600.5), C(601, 606), C(5400, 5403), C(1801, 1806)]
        caps = [G, W("then drive all night fine, pack the car"), CR, W("nobody told me anything that is the problem")]
        res = self.run_lines(cuts, caps, plan=plan_no_end, subs=SUBS2)
        self.assertEqual(res[2]["scene"], 1)
        self.assertEqual(res[2]["text"], "you never listened to me")

    def test_bad_cut_before_second_scene_opening_gets_first_scene_opening(self):
        # scene 0 has no good cut; the first good cut of scene 1 already starts on scene 1's opening line
        cuts = [C(5400, 5403), C(1798, 1801), C(1801, 1806)]
        caps = [CR, W("you never listened to me"), W("nobody told me anything that is the problem")]
        res = self.run_lines(cuts, caps, plan=PLAN2, subs=SUBS2)
        self.assertEqual(res[0]["scene"], 0)
        self.assertEqual(res[0]["text"], "we should leave before dark")

    def test_unconfirmed_exact_cut_never_falls_back_to_credits_captions(self):
        b_src = open(os.path.join(HERE, "..", "scripts", "build2.py"), encoding="utf-8").read()
        self.assertIn('pl_.get("src") == "unconfirmed"', b_src)
        q_src = open(os.path.join(HERE, "..", "scripts", "plan_queue.py"), encoding="utf-8").read()
        self.assertIn('"credits"', q_src)

    def test_credits_cut_starting_in_short_pause(self):
        cuts = [C(598, 600.6), C(5400, 5403.3), C(5403.3, 5406.4), C(607, 609.2)]
        res = self.run_lines(cuts, [W("we should leave"), CR, CR, E])
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[2]["text"], "fine, pack the car")

    def test_plan_stating_the_cut_line_wins_on_credits(self):
        cuts = [C(598, 601), C(5400, 5403, own="fine, pack the car"), C(5403, 5406), C(607, 609.2)]
        res = self.run_lines(cuts, [G, CR, CR, E])
        self.assertEqual(res[1]["text"], "fine, pack the car")
        self.assertEqual(res[1]["src"], "cut")

    def test_scene_first_cut_on_credits_is_planned_opening(self):
        cuts = [C(5400, 5403), C(5403, 5406), C(604, 607), C(607, 609.2)]
        res = self.run_lines(cuts, [CR, CR, W("fine, pack the car"), E])
        self.assertEqual(res[0]["text"], "we should leave before dark")

    def test_tail_running_to_planned_end_is_placed(self):
        cuts = [C(598, 601), C(5400, 5403), C(5403, 5408.2)]
        res = self.run_lines(cuts, [G, CR, CR])
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[2]["text"], "fine, pack the car")

    def test_skipped_footage_with_several_possible_lines_stays_unconfirmed(self):
        # the cuts are shorter than the stretch between the good cuts: skipped footage, start not unique
        cuts = [C(598, 601), C(5400, 5401.4), C(5401.4, 5403.2), C(607, 609.2)]
        res = self.run_lines(cuts, [G, CR, CR, E])
        self.assertEqual(res[1]["text"], "")
        self.assertEqual(res[2]["text"], "")

    def test_next_scene_first_cut_on_credits_not_given_previous_scene_line(self):
        cuts = [C(598, 600.5), C(601, 606), C(5400, 5403), C(1801, 1806)]
        caps = [G, W("then drive all night fine, pack the car"), CR, W("nobody told me anything that is the problem")]
        res = self.run_lines(cuts, caps, plan=PLAN2, subs=SUBS2)
        self.assertEqual(res[2]["scene"], 1)
        self.assertEqual(res[2]["text"], "you never listened to me")

    def test_previous_scene_tail_on_credits_keeps_its_scene(self):
        cuts = [C(598, 600.5), C(600.5, 603), C(5400, 5403), C(1798, 1801), C(1801, 1806)]
        caps = [G, W("then drive all night"), CR, W("you never listened to me"),
                W("nobody told me anything that is the problem")]
        res = self.run_lines(cuts, caps, plan=PLAN2, subs=SUBS2)
        self.assertEqual(res[2]["scene"], 0)
        self.assertEqual(res[2]["text"], "fine, pack the car")


class LaterPieceFromClipCaptions(unittest.TestCase):
    L = [(100.0, 102.0, "planned opening line here"), (103.0, 105.0, "middle line of the scene"),
         (106.0, 108.0, "and the later line spoken"), (109.0, 111.0, "closing line of scene"),
         (800.0, 802.0, "planned opening line here"), (803.0, 805.0, "middle line of the scene"),
         (806.0, 808.0, "and the later line spoken"), (809.0, 811.0, "closing line of scene"),
         (3000.0, 3004.0, "directed by someone")]

    @staticmethod
    def words(t, s):
        return [(t + 0.3 * j, t + 0.25 + 0.3 * j, w) for j, w in enumerate(s.split())]

    def piece(self, clip):
        return {"k": 0, "src_t": 3000.0, "dur": 2.3, "text": "planned opening line here",
                "end_text": "closing line of scene", "piece_off": 6.0, "beat_caps": "directed by", "clip_caps": clip}

    def test_earlier_clip_words_anchor_the_piece_line(self):
        clip = self.words(0.7, "planned opening line here") + self.words(3.7, "middle line of the scene") + \
            [(6.7, 7.0, "directed"), (7.0, 7.5, "by")]
        db = self.piece(clip)
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), \
             mock.patch.object(B, "_esub_src", lambda s: False), mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            self.assertEqual(B.piece_line_from_offset(db, {0: "s"}, lambda k: self.L), "")
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 2.3, audio_check=lambda *a: True,
                                                piece_line_fn=B.piece_line_of)
        self.assertAlmostEqual(got[1], 805.85, places=1)

    def test_disagreeing_occurrences_stay_unknown(self):
        clip = self.words(0.7, "planned opening line here") + self.words(3.7, "middle line of the scene") + \
            [(6.7, 7.0, "directed"), (7.0, 7.5, "by")]
        L3 = list(self.L)
        L3[6] = (806.0, 807.0, "something else said here")
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_clip_caps(self.piece(clip), {0: "s"}, lambda k: L3), "")

    def test_opening_anchor_only_when_first_piece_is_clean(self):
        db = self.piece([(6.7, 7.0, "directed"), (7.0, 7.5, "by")])
        first = {"k": 0, "src_t": 2994.0, "piece_off": 0.0, "text": "planned opening line here",
                 "beat_caps": "planned opening line here"}
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L, [first, db]),
                             "and the later line spoken")
            bad_first = dict(first, beat_caps="directed by someone")
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L, [bad_first, db]), "")

    def test_later_clip_words_anchor_bad_piece_when_earlier_missing(self):
        clip = [(6.7, 7.0, "directed"), (7.0, 7.5, "by")] + self.words(9.7, "closing line of scene")
        db = self.piece(clip)
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")),              mock.patch.object(B, "_esub_src", lambda s: False), mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L), "and the later line spoken")
            got = B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 2.3, audio_check=lambda *a: True,
                                                piece_line_fn=B.piece_line_of)
        self.assertAlmostEqual(got[1], 805.85, places=1)

    def test_later_sibling_beat_caps_anchor_bad_piece(self):
        db = self.piece([(6.7, 7.0, "directed"), (7.0, 7.5, "by")])
        bad_first = {"k": 0, "src_t": 2994.0, "piece_off": 0.0, "text": "planned opening line here",
                     "beat_caps": "directed by someone"}
        later_sib = {"k": 0, "src_t": 3003.0, "piece_off": 9.0, "dur": 2.3, "text": "planned opening line here",
                     "beat_caps": "closing line of scene"}
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L, [bad_first, db, later_sib]),
                             "and the later line spoken")

    def test_sibling_piece_whisper_anchors_bad_piece(self):
        db = self.piece([(6.7, 7.0, "directed"), (7.0, 7.5, "by")])
        sib = {"k": 0, "src_t": 2997.0, "piece_off": 3.0, "dur": 2.3, "text": "planned opening line here",
               "beat_caps": "directed by someone"}
        heard = self.words(0.7, "middle line of the scene")
        with mock.patch.object(B, "src_words", lambda src, st, d: heard if abs(st - 2997.0) < 0.1 else []),              mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L, [sib, db]),
                             "and the later line spoken")

    def test_later_piece_with_all_siblings_on_credits_stays_unknown(self):
        db = self.piece([(6.7, 7.0, "directed"), (7.0, 7.5, "by")])
        bad_sib = {"k": 0, "src_t": 3003.0, "piece_off": 9.0, "dur": 2.3, "text": "planned opening line here",
                   "beat_caps": "directed by someone"}
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_clip_caps(db, {0: "s"}, lambda k: self.L, [db, bad_sib]), "")


if __name__ == "__main__":
    unittest.main()
