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


if __name__ == "__main__":
    unittest.main()
