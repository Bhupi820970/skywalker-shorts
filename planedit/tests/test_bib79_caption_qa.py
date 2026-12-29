import inspect, os, re, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import kw_caps as KW
import srt_caps as SC

BOX = (0, 1337, 2160, 1033)

def _t(s):
    h, m, x = s.split(":"); return int(h) * 3600 + int(m) * 60 + float(x)

def events(path):
    out = []
    for ln in open(path):
        if ln.startswith("Dialogue:"):
            p = ln.split(",", 9); out.append((_t(p[1]), _t(p[2]), p[9].strip()))
    return out

def render(words, hl=None, **kw):
    d = tempfile.mkdtemp(); p = os.path.join(d, "c.ass")
    q = KW.build(words, p, BOX, (0, 1033), lambda t: [], hl or {}, 2160, 3840, fx="minimal_pro", **kw)
    return q, events(p)

def W(*ws):
    return [{"word": w, "t0": a, "t1": b} for w, a, b in ws]

class Overlap(unittest.TestCase):
    def test_fast_chunks_never_overlap(self):
        words = W(("ONE.", 0.0, 0.4), ("TWO.", 0.45, 0.9), ("THREE.", 0.95, 1.4), ("FOUR.", 1.42, 1.5), ("FIVE.", 1.52, 2.0))
        q, ev = render(words)
        rows = q["chunks"]
        self.assertGreaterEqual(len(rows), 2)
        for a, b in zip(rows, rows[1:]):
            self.assertLessEqual(a["t1"], b["t0"] + 1e-6, rows)
        for i, (a0, a1, _) in enumerate(ev):
            for b0, b1, _ in ev[i + 1:]:
                if a0 != b0: self.assertFalse(a0 < b1 - 1e-3 and b0 < a1 - 1e-3, (a0, a1, b0, b1))

class PlannedColourOnly(unittest.TestCase):
    def test_chunk_without_planned_keyword_is_white(self):
        self.assertEqual(KW.colours([("HELLO", 0, 1), ("EVERYBODY", 1, 2)], {}, [0]), ["#FFFFFF", "#FFFFFF"])
    def test_planned_keyword_keeps_colour(self):
        self.assertEqual(KW.colours([("HELLO", 0, 1), ("EVERYBODY", 1, 2)], {"everybody": "#FF0000"}, [0]), ["#FFFFFF", "#FF0000"])

class PhraseMode(unittest.TestCase):
    def test_phrase_mode_shows_whole_chunk_at_once(self):
        words = W(("THIS", 0.0, 0.4), ("IS", 0.4, 0.7), ("A", 0.7, 0.9), ("PHRASE", 0.9, 1.5))
        _, ev = render(words, phrase_mode=True)
        self.assertTrue(ev)
        self.assertFalse(any("alpha&HFF&" in t for _, _, t in ev))
        self.assertEqual(len({(a, b) for a, b, _ in ev}), 1)
        _, ev2 = render(words)
        self.assertTrue(any("alpha&HFF&" in t for _, _, t in ev2))

class SubtitleFit(unittest.TestCase):
    def test_default_min_fit_is_half(self):
        self.assertEqual(inspect.signature(SC.srt_caption).parameters["min_fit"].default, 0.50)
    def test_translated_subtitle_with_partial_overlap_is_rejected(self):
        cues = [(10.0, 14.0, "we must protect everyone here today friend")]
        heard = [(0.5 + i * 0.4, 0.85 + i * 0.4, w) for i, w in enumerate(
            ["i", "shall", "never", "forgive", "anyone", "who", "hurt", "my", "friend"])]
        caps, info = SC.srt_caption(cues, 9.5, 5.0, heard)
        self.assertIsNone(caps)
        self.assertEqual(info.get("reason"), "subtitle_does_not_fit_audio")
    def test_matching_subtitle_still_used(self):
        cues = [(100.0, 103.0, "Nobody here has seen the postman tonight.")]
        ws = [(1.0 + i * 0.4, 1.35 + i * 0.4, w) for i, w in enumerate("nobody here has seen the sand men tonight".split())]
        caps, _ = SC.srt_caption(cues, 99.0, 6.0, ws)
        self.assertIsNotNone(caps)

class BuildOrder(unittest.TestCase):
    def src(self):
        return open(os.path.join(os.path.dirname(__file__), "..", "scripts", "build2.py")).read()
    def test_subtitle_replacement_runs_before_sync_qa(self):
        s = self.src()
        i = s.index("_sc = None if _es else srt_caps_for_cut(_Lr")
        j = s.index('QA["sync"].append({"block": s["order"]', i - 3000)
        self.assertLess(i, j)
        self.assertEqual(s.count("_sc = None if _es else srt_caps_for_cut(_Lr"), 1)
    def test_phrase_mode_wired_for_esub(self):
        src = self.src()
        self.assertIn('"phrase": bool(_es)', src)
        self.assertIn('"phrase": bool(_esub_src(src))', src)

class DanglingTail(unittest.TestCase):
    def setUp(self):
        import build2
        self.f = build2.drop_dangling_tail
    def test_drops_trailing_fragment_after_sentence_end(self):
        caps = [(0, 1, "IS"), (1, 2, "IT"), (2, 3, "FUNNY."), (4.7, 4.9, "THAT'S")]
        self.assertEqual([w for *_, w in self.f(caps, 5.0)], ["IS", "IT", "FUNNY."])
    def test_drops_two_word_fragment_after_comma(self):
        caps = [(0, 0.5, "I"), (0.5, 1, "AMUSE"), (1, 2, "YOU,"), (4.6, 4.75, "WHAT"), (4.75, 4.95, "DO")]
        self.assertEqual(len(self.f(caps, 5.0)), 3)
    def test_keeps_complete_sentence_and_early_words(self):
        caps = [(0, 1, "IS"), (1, 2, "FUNNY."), (2, 3, "YES.")]
        self.assertEqual(self.f(caps, 3.2), caps)
        caps = [(0, 1, "FUNNY."), (1, 2, "SO"), (2, 3, "WHAT")]
        self.assertEqual(self.f(caps, 6.0), caps)
    def test_never_leaves_fewer_than_three_words(self):
        caps = [(0, 1, "FUNNY."), (1, 2, "OK."), (4.7, 4.9, "THAT'S")]
        self.assertEqual(self.f(caps, 5.0), caps)

if __name__ == "__main__":
    unittest.main()
