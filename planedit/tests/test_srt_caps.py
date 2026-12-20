"""BiBi Dec 20: caption words come from the English subtitle (never misheard words), every subtitle line inside
the cut gets a caption even when speech recognition missed it, and captions stay in the bottom band.
Run: python3 -m pytest -q tests/test_srt_caps.py   (pure data: no audio, no models, no network)."""
import os, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import srt_caps as SC  # noqa: E402
import kw_caps as KW  # noqa: E402


def heard(words, t0=0.0, step=0.3):
    return [(t0 + i * step, t0 + i * step + 0.25, w) for i, w in enumerate(words)]


class CleanCue(unittest.TestCase):
    def test_tags_sdh_speaker_lyrics(self):
        self.assertEqual(SC.clean_cue("<i>MAN: Where are you going?</i>"), "Where are you going?")
        self.assertEqual(SC.clean_cue("[door slams] - Stop! - (gasps) No."), "Stop! No.")
        self.assertEqual(SC.clean_cue("{\\an8}Hello\\Nthere"), "Hello there")
        self.assertEqual(SC.clean_cue("\u266a la la la \u266a"), "")
        self.assertEqual(SC.clean_cue("[MUSIC PLAYING]"), "")


class SubtitleWords(unittest.TestCase):
    def test_misheard_words_are_replaced_by_subtitle_words(self):
        # subtitle cue at source 100..103 s, cut starts at 99 s -> spoken 1..4 s in the clip
        cues = [(100.0, 103.0, "Nobody here has seen the Sandman tonight.")]
        ws = heard(["nobody", "here", "has", "seen", "the", "sand", "men", "tonight"], 1.0)
        caps, info = SC.srt_caption(cues, 99.0, 6.0, ws)
        self.assertEqual([w for _, _, w in caps], "Nobody here has seen the Sandman tonight.".split())
        self.assertTrue(info["used"])
        # timing comes from the heard words
        self.assertAlmostEqual(caps[0][0], 1.0, places=2)
        self.assertAlmostEqual(caps[4][0], ws[4][0], places=2)

    def test_quiet_line_nobody_heard_still_gets_its_caption(self):
        cues = [(10.0, 12.0, "Where did it go?"),
                (14.0, 16.5, "Into the river under the old bridge."),      # whispered: not heard at all
                (17.0, 18.0, "Exactly.")]
        ws = heard(["where", "did", "it", "go"], 0.1, 0.4) + heard(["exactly"], 7.1)
        caps, _ = SC.srt_caption(cues, 9.9, 9.0, ws)
        words = [w for _, _, w in caps]
        self.assertEqual(words, "Where did it go? Into the river under the old bridge. Exactly.".split())
        mid = [a for a, _, w in caps if w in ("river", "bridge.")]
        self.assertTrue(all(3.9 <= a <= 6.7 for a in mid), mid)        # inside its own cue window
        starts = [a for a, _, _ in caps]
        self.assertEqual(starts, sorted(starts))

    def test_whole_clip_unheard_uses_cue_times(self):
        cues = [(50.0, 52.0, "Pick one."), (53.0, 55.0, "Pick one, buddy.")]
        caps, _ = SC.srt_caption(cues, 49.0, 7.0, [])
        self.assertEqual([w for _, _, w in caps], ["Pick", "one.", "Pick", "one,", "buddy."])
        self.assertTrue(all(0.0 <= a < 7.0 for a, _, _ in caps))

    def test_constant_offset_of_another_release_is_measured(self):
        cues = [(20.0, 22.0, "Are you ready now?"), (23.0, 25.0, "Well I'm the only one here.")]
        ws = heard(["are", "you", "ready", "now"], 1.6, 0.4) + heard(["well", "im", "the", "only", "one", "here"], 4.6)
        caps, info = SC.srt_caption(cues, 19.0, 8.0, ws)
        self.assertAlmostEqual(info["offset"], 0.6, delta=0.2)
        self.assertEqual(len(caps), 10)

    def test_only_words_inside_the_cut(self):
        cues = [(5.0, 6.0, "before the cut"), (10.0, 11.0, "inside the cut"), (20.0, 21.0, "after the cut")]
        caps, _ = SC.srt_caption(cues, 9.5, 3.0, heard(["inside", "the", "cut"], 0.5))
        self.assertEqual([w for _, _, w in caps], ["inside", "the", "cut"])

    def test_subtitle_of_other_audio_is_rejected(self):
        cues = [(10.0, 13.0, "Completely different words appear in this subtitle cue right here.")]
        ws = heard(["the", "weather", "is", "lovely", "today", "my", "friend", "isnt", "it"], 0.5)
        caps, info = SC.srt_caption(cues, 9.5, 5.0, ws)
        self.assertIsNone(caps)
        self.assertEqual(info.get("reason"), "subtitle_does_not_fit_audio")

    def test_no_subtitle_words_in_cut(self):
        self.assertIsNone(SC.srt_caption([], 0.0, 5.0, heard(["hi"]))[0])
        self.assertIsNone(SC.srt_caption([(100.0, 101.0, "far away")], 0.0, 5.0, heard(["hi"]))[0])


class BottomBand(unittest.TestCase):
    BOX = (0, 1312, 2160, 1216)          # landscape picture box on the 2160x3840 canvas

    def build(self, faces, rows=(0, 1216), side_clear=0):
        import tempfile
        words = [{"t0": i * 0.4, "t1": i * 0.4 + 0.3, "word": w} for i, w in enumerate("WE HOLD THE LINE".split())]
        with tempfile.TemporaryDirectory() as d:
            return KW.build(words, os.path.join(d, "c.ass"), self.BOX, rows, lambda t: faces, {}, 2160, 3840,
                            side_clear=side_clear)

    def test_face_at_bottom_does_not_move_captions_up(self):
        bx, by, bw, bh = self.BOX
        q = self.build([(700, by + 800, 700, 400)])
        for r in q["chunks"]:
            self.assertGreater(r["y"], by + bh * 0.80)          # bottom band, never mid-frame / top
        q2 = self.build([])
        self.assertEqual({r["y"] for r in q["chunks"]}, {r["y"] for r in q2["chunks"]})

    def test_dark_lower_rows_still_bottom(self):
        bx, by, bw, bh = self.BOX
        q = self.build([], rows=(0, int(bh * 0.55)))            # dark scene: picture "ends" mid-box
        self.assertTrue(all(r["y"] > by + bh * 0.80 for r in q["chunks"]))

    def test_side_clear_keeps_text_off_corner(self):
        q = self.build([], side_clear=500)
        self.assertTrue(all(r["x"] - r["w"] / 2 >= 500 - 1 for r in q["chunks"]))


if __name__ == "__main__":
    unittest.main()
