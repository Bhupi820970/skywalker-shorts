"""Pure-code paraphrase/content-word scene matching (no AI required): handles dub-vs-subtitle wording or
reordered words while strictly rejecting unrelated scenes. Generic words only."""
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import build2 as B  # noqa: E402


def mk_words(text, t0=1200.0, step=0.35):
    out = []
    t = t0
    for tok in text.split():
        w = B.W(B.norm(tok).replace(" ", ""))
        w.raw = tok
        out.append((t, t + step - 0.05, w))
        t += step
    return out


class ParaphraseMatch(unittest.TestCase):
    def test_reordered_dub_paraphrase_found_from_sentence_start(self):
        # Prior unrelated sentence with a pause before the target sentence
        ws = mk_words("The weather stayed calm all morning.", t0=1190.0)
        ws += mk_words(
            "Hikers leave so often on this trail that most park rangers carry extra rope. "
            "Not Sam, though. He always checks every bridge twice before sunset.",
            t0=1229.3,
        )
        m = B.paraphrase_match_words(
            ws,
            "Most park rangers see so many hikers around them leave,",
            "must be nice.",
            ap=1230.0,
            pad=[0.2, 0.35],
            cap=25.0,
        )
        self.assertIsNotNone(m)
        self.assertTrue(m["verified"])
        self.assertEqual(m["method"], "vocals_transcript")
        self.assertEqual(m["caption"][0].lower().strip(".,?!"), "hikers")
        self.assertTrue(m["paraphrase_start"].lower().startswith("hikers"))
        self.assertAlmostEqual(m["st"], 1229.1, delta=0.1)

    def test_random_unrelated_scene_is_rejected(self):
        ws = mk_words(
            "Sounds fair enough to me so we keep walking down the valley tonight until breakfast arrives.",
            t0=1000.0,
        )
        m = B.paraphrase_match_words(
            ws,
            "Write the number down on that card for me",
            "Exactly what I needed my friend",
            ap=1005.0,
            pad=[0.2, 0.35],
            cap=24.0,
        )
        self.assertIsNone(m)

    def test_sub_paraphrase_centers_locates_reworded_cue(self):
        L = [
            (100.0, 103.0, "The rain finally stopped around noon."),
            (1229.0, 1233.0, "Hikers leave so often on this trail that most park rangers carry rope."),
            (1400.0, 1403.0, "Let us head back to the cabin now."),
        ]
        centers = B.sub_paraphrase_centers(L, "Most park rangers see so many hikers around them leave", ap=1250.0)
        self.assertTrue(centers)
        self.assertAlmostEqual(centers[0], 1229.0, delta=0.1)

    def test_cached_block_accepts_paraphrased_audio_and_rejects_unrelated(self):
        s = {
            "dialogue_start_text": "Most park rangers see so many hikers around them leave,",
            "dialogue_end_text": "must be nice.",
        }
        good_ws = mk_words(
            "Hikers leave so often on this trail that most park rangers carry extra rope.",
            t0=0.2,
        )
        bad_ws = mk_words("The coffee machine broke down before noon yesterday.", t0=0.2)
        with mock.patch.object(B, "src_words", return_value=good_ws):
            m = B.cached_block("clip.mp4", [], s, [1229.1, 1251.7], 25.0)
        self.assertIsNotNone(m)
        self.assertTrue(m["verified"])
        self.assertEqual(m["caption"][0].lower(), "hikers")

        with mock.patch.object(B, "src_words", return_value=bad_ws):
            m2 = B.cached_block("clip.mp4", [], s, [1229.1, 1251.7], 25.0)
        self.assertIsNone(m2)


if __name__ == "__main__":
    unittest.main()
