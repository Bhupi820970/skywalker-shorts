"""BiBi Dec 24: planned lines of exact-copy cuts on credits / intro are settled from the file itself
(speech recognition of the cut's own audio, neighbouring good cuts, source subtitles), never from an
unconfirmed position or offset guess; other AI keys are tried after Gemini."""
import json, os, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import build2 as B          # noqa: E402
import ai_scene_finder as A  # noqa: E402

PLAN1 = {"scenes": [{"dialogue_start_text": "we should leave before dark", "approx_time": "00:10:00"}]}
SUBS = [(598.0, 600.5, "we should leave before dark"), (601.0, 603.0, "then drive all night"),
        (604.0, 606.0, "fine, pack the car"), (607.0, 609.0, "and lock the door"),
        (5400.0, 5404.0, "directed by someone")]


def _spans(cuts, caps):
    out, at = [], 0.0
    for i, c in enumerate(cuts):
        d = c["en"] - c["st"]
        out.append(("main", c["st"], d, d, at, c["kind"], caps[i]))
        at += d
    return out


class BracketedByGoodCuts(unittest.TestCase):
    def test_one_line_between_good_cuts_is_confirmed_without_ai(self):
        cuts = [{"kind": "dialogue", "st": 597.8, "en": 600.6, "own_line": ""},
                {"kind": "dialogue", "st": 5400.0, "en": 5402.3, "own_line": ""},
                {"kind": "dialogue", "st": 604.0, "en": 606.2, "own_line": ""}]
        caps = [[(0.1, 0.5, "we"), (0.5, 1.0, "should"), (1.0, 1.5, "leave")], [(0.1, 0.5, "directed")],
                [(0.1, 0.5, "fine"), (0.5, 1.0, "pack"), (1.0, 1.5, "the"), (1.5, 2.0, "car")]]
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, caps), PLAN1, lambda k: SUBS, gemini_fn=None)
        self.assertEqual(res[1]["text"], "then drive all night")
        self.assertEqual(res[1]["src"], "neighbours")

    def test_lone_credits_cut_of_single_scene_plan_is_scene_opening(self):
        cuts = [{"kind": "dialogue", "st": 5400.0, "en": 5403.0, "own_line": ""}]
        res = B.exact_cut_planned_lines(cuts, _spans(cuts, [[(0, 1, "copyright")]]), PLAN1, lambda k: SUBS)
        self.assertIn(res[0]["src"], ("neighbours", "unconfirmed"))


class OffsetPieceNeedsConfirmation(unittest.TestCase):
    L = [(100.0, 102.0, "planned opening line here"), (106.0, 108.0, "and the later line spoken"),
         (800.0, 802.0, "planned opening line here"), (806.0, 808.0, "and the later line spoken"),
         (3000.0, 3004.0, "directed by someone")]

    def test_offset_on_credits_without_audio_proof_rejected(self):
        db = {"k": 0, "src_t": 3000.0, "dur": 3.0, "text": "planned opening line here", "piece_off": 6.0}
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no audio")):
            self.assertEqual(B.piece_line_from_offset(db, {0: "s"}, lambda k: self.L), "")

    def test_offset_confirmed_by_whisper_of_piece_audio(self):
        db = {"k": 0, "src_t": 3000.0, "dur": 3.0, "text": "planned opening line here", "piece_off": 6.0}
        heard = [(0.2, 0.6, "and"), (0.6, 0.9, "the"), (0.9, 1.3, "later"), (1.3, 1.6, "line"), (1.6, 2.0, "spoken")]
        with mock.patch.object(B, "src_words", lambda *a, **k: heard), mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_offset(db, {0: "s"}, lambda k: self.L), "and the later line spoken")

    def test_offset_contradicted_by_whisper_rejected(self):
        db = {"k": 0, "src_t": 3000.0, "dur": 3.0, "text": "planned opening line here", "piece_off": 6.0}
        with mock.patch.object(B, "src_words", lambda *a, **k: [(0.2, 0.6, "something"), (0.6, 1.0, "else")]), \
             mock.patch.object(B, "_esub_src", lambda s: False):
            self.assertEqual(B.piece_line_from_offset(db, {0: "s"}, lambda k: self.L), "")

    def test_unconfirmed_offset_piece_not_placed(self):
        db = {"k": 0, "src_t": 3000.0, "dur": 3.0, "text": "planned opening line here", "piece_off": 6.0,
              "beat_caps": "directed by someone"}
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no")), \
             mock.patch.object(B, "_src_spot_bad", lambda *a, **k: False):
            self.assertIsNone(B.find_clean_dialogue_footage(db, {0: "s"}, lambda k: self.L, [], 3.0,
                                                            audio_check=lambda *a: True, piece_line_fn=B.piece_line_of))


class OtherKeysAfterGemini(unittest.TestCase):
    def test_other_provider_answers_when_gemini_missing(self):
        ans = {"choices": [{"message": {"content": json.dumps({"lines": {"C0": {"scene": 0, "line": "pack the car"}}})}}]}
        with mock.patch.object(A, "keys", lambda env=None: {"gemini": [], "groq": [(1, "x")], "openrouter": []}), \
             mock.patch.object(A, "_is_dead", lambda *a: False):
            got = A.identify_planned_lines([("C0", {"pos": 1})], [{"start": "x"}], post=lambda *a: (200, json.dumps(ans)))
        self.assertEqual(got["C0"]["line"], "pack the car")

    def test_no_keys_returns_none(self):
        with mock.patch.object(A, "keys", lambda env=None: {"gemini": [], "groq": [], "openrouter": []}):
            self.assertIsNone(A.identify_planned_lines([("C0", {})], [{"start": "x"}]))


if __name__ == "__main__":
    unittest.main()
