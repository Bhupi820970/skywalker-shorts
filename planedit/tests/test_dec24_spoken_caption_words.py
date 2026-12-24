"""Caption words follow what is actually spoken: when the clip's own audio clearly says a different word at a
position bracketed by matching words, the caption shows the heard word at the heard word's time. Mishears,
spelling/inflection variants, split words, unheard words and low-confidence heard words keep the subtitle wording.
Generic words only. Run: python3 -m pytest -q tests/test_dec24_spoken_caption_words.py"""
import os, sys, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import srt_caps as SC  # noqa: E402


class HW(str):
    raw = ""
    prob = None


def heard(items, t0=0.0, step=0.3, prob=0.95):
    out = []
    for i, it in enumerate(items):
        w, p = it if isinstance(it, tuple) else (it, prob)
        x = HW(w.lower().strip(".,?!")); x.raw = w; x.prob = p
        out.append((t0 + i * step, t0 + i * step + 0.25, x))
    return out


def caps_of(words, t0=0.0, step=0.3):
    return [(t0 + i * step, t0 + i * step + 0.25, w) for i, w in enumerate(words)]


def words(caps):
    return [str(w) for _, _, w in caps]


class SpokenWords(unittest.TestCase):
    def test_different_heard_word_between_matching_words_is_shown(self):
        caps = caps_of(["Not", "tennis,", "though."])
        ws = heard(["Not", "Robin,", "though."])
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual(words(out), ["Not", "Robin,", "though."])
        self.assertEqual(n, 1)
        self.assertAlmostEqual(out[1][0], ws[1][0], places=3)          # timed by the heard word

    def test_different_heard_phrase_between_matching_words_is_shown(self):
        caps = caps_of("You've surely put something dreadful in my mouth this time.".split())
        ws = heard("youve put quite the abomination in my mouth this time".split())
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertIn("abomination", words(out))
        self.assertNotIn("dreadful", words(out))
        self.assertNotIn("something", words(out))
        self.assertGreaterEqual(n, 1)

    def test_split_mishear_keeps_subtitle_word(self):
        caps = caps_of("Nobody here has seen the Sandman tonight.".split())
        ws = heard("nobody here has seen the sand men tonight".split())
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual(words(out), "Nobody here has seen the Sandman tonight.".split())
        self.assertEqual(n, 0)

    def test_joined_mishear_keeps_subtitle_words(self):
        caps = caps_of("Look at the sand man over there.".split())
        ws = heard("look at the sandman over there".split())
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual(words(out), "Look at the sand man over there.".split())
        self.assertEqual(n, 0)

    def test_near_spelling_or_inflection_keeps_subtitle_word(self):
        for sub, hr in (("bit", "but"), ("color", "colour"), ("died", "die"), ("going", "goin")):
            caps = caps_of(["we", sub, "home"])
            out, n = SC.prefer_heard_words(caps, heard(["we", hr, "home"]))
            self.assertEqual(words(out), ["we", sub, "home"], (sub, hr))
            self.assertEqual(n, 0)

    def test_unheard_word_keeps_subtitle_word(self):
        caps = caps_of("Are you surely ready for this?".split())
        ws = heard("are you ready for this".split())
        out, n = SC.prefer_heard_words(caps, ws)
        self.assertEqual(words(out), "Are you surely ready for this?".split())
        caps2 = caps_of("Into the river under the old bridge.".split())
        out2, _ = SC.prefer_heard_words(caps2, [])
        self.assertEqual(words(out2), words(caps2))

    def test_low_confidence_heard_word_keeps_subtitle_word(self):
        caps = caps_of(["Not", "tennis,", "though."])
        out, n = SC.prefer_heard_words(caps, heard([("Not", 0.99), ("Robin", 0.2), ("though.", 0.9)]))
        self.assertEqual(words(out), ["Not", "tennis,", "though."])
        self.assertEqual(n, 0)
        no_prob = [(a, b, str(w)) for a, b, w in heard(["Not", "Robin,", "though."])]
        out2, n2 = SC.prefer_heard_words(caps, no_prob)
        self.assertEqual(words(out2), ["Not", "tennis,", "though."])
        self.assertEqual(n2, 0)

    def test_audio_supporting_the_subtitle_word_keeps_it(self):
        caps = caps_of(["Not", "tennis,", "though."])
        ws = heard(["Not", "Robin,", "though."])
        out, n = SC.prefer_heard_words(caps, ws, support=lambda a, b, w: 0.9)
        self.assertEqual(words(out), ["Not", "tennis,", "though."])
        out2, n2 = SC.prefer_heard_words(caps, ws, support=lambda a, b, w: 0.05)
        self.assertEqual(words(out2), ["Not", "Robin,", "though."])
        out3, n3 = SC.prefer_heard_words(caps, ws, support=lambda a, b, w: None)
        self.assertEqual(words(out3), ["Not", "tennis,", "though."])

    def test_difference_at_the_edge_is_not_bracketed_and_keeps_subtitle(self):
        caps = caps_of(["tennis,", "though.", "yes"])
        out, n = SC.prefer_heard_words(caps, heard(["Robin", "though.", "yes"]))
        self.assertEqual(words(out), ["tennis,", "though.", "yes"])

    def test_extra_heard_words_are_not_inserted(self):
        caps = caps_of("we go home".split())
        out, n = SC.prefer_heard_words(caps, heard("we go now home".split()))
        self.assertEqual(words(out), "we go home".split())


class Wiring(unittest.TestCase):
    def test_wrapper_uses_transcription_pass_and_keeps_caps_on_failure(self):
        import build2 as B
        caps = caps_of(["Not", "tennis,", "though."])
        ws = heard(["Not", "Robin,", "though."])
        with mock.patch.object(B, "src_words", lambda *a, **k: ws), \
             mock.patch.object(B, "forced_align", lambda arr, txt: [(a, b, w, 0.05) for a, b, w in caps]), \
             mock.patch.object(B, "vocals", lambda *a, **k: None):
            out = B.spoken_caption_words("x", 0.0, 3.0, caps, 1)
        self.assertEqual(words(out), ["Not", "Robin,", "though."])
        with mock.patch.object(B, "src_words", side_effect=RuntimeError("no audio")):
            self.assertEqual(B.spoken_caption_words("x", 0.0, 3.0, caps, 1), caps)

    def test_japanese_audio_captions_are_not_changed(self):
        src = open(os.path.join(ROOT, "scripts", "build2.py")).read()
        i = src.index('caps = esub_caps(real_subs(k)[0], m["st"], d); n_interp = 0; tsrc = "esub_cues"')
        j = src.index('caps = spoken_caption_words(srcs[k], m["st"], d, caps, s["order"])', i)
        seg = src[i:j]
        self.assertIn("if _es:", seg)
        self.assertIn("else:", seg[seg.index("if _es:"):])
        k = src.index("caps = esub_caps(real_subs_x(k)[0], c[\"st\"], d)")
        self.assertLess(k, src.index('caps = spoken_caption_words(src, c["st"], d, caps, i + 1)'))
        self.assertIn('elif c["kind"] == "dialogue":', src[k:src.index('caps = spoken_caption_words(src, c["st"], d, caps, i + 1)')])


if __name__ == "__main__":
    unittest.main()
