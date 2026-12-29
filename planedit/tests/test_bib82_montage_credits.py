"""Montage credits: Gemini vision replaces credits (including colourful credits & credits over live footage)
with clean shots from the same scene, verifies before joining and after rendering, and never cancels the edit."""
import json, os, subprocess, sys, tempfile, unittest
import numpy as np
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import ai_scene_finder as A  # noqa: E402
import build2 as B  # noqa: E402


def credit_drawing(seed=0):
    """Dark flat drawn background with thin reddish credit text (illustrated end credits)."""
    rng = np.random.default_rng(seed)
    img = np.zeros((90, 160, 3), np.uint8); img[:] = (50, 48, 54)
    for y in range(10, 80, 14):                      # faint blueprint lines
        img[y:y + 1, 8:150] = (70, 66, 72)
    for x in range(20, 150, 25):
        img[8:82, x:x + 1] = (70, 66, 72)
    for i in range(3):                              # red credit text rows
        y = 30 + i * 9
        for x in range(50, 110, 4):
            img[y:y + 3, x:x + 2] = (120, 40, 40)
    img = np.clip(img.astype(int) + rng.integers(-2, 3, img.shape), 0, 255).astype(np.uint8)
    return img


def silhouette_card():
    img = np.zeros((90, 160, 3), np.uint8); img[:] = (215, 212, 205)
    img[20:90, 60:100] = (25, 25, 25)
    for y in range(0, 90, 18):
        img[y:y + 1, :] = (170, 168, 162)
    return img


def scene_frame(seed=1, muted=False):
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 1, 90)[:, None]; x = np.linspace(0, 1, 160)[None, :]
    img = np.zeros((90, 160, 3), np.float32)
    img[..., 0] = 60 + 150 * x; img[..., 1] = 90 + 80 * y; img[..., 2] = 140 - 90 * x
    img[50:85, 40:80] = (40, 35, 30)
    if muted:
        g = img.mean(axis=2, keepdims=True); img = g + (img - g) * 0.35
    img += rng.normal(0, 3, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def write_video(path, parts, fps=10):
    """parts: [(frame, seconds)] -> mp4"""
    raw = b"".join(f.tobytes() * int(round(s * fps)) for f, s in parts)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "160x90", "-r", str(fps),
                    "-i", "-", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", path], input=raw, check=True)


def make_dummy_jpg(path, color=(80, 120, 160)):
    Image.new("RGB", (160, 90), color).save(path, "JPEG")
    return path


class CreditFrames(unittest.TestCase):
    def test_credit_drawings_and_cards_detected(self):
        self.assertTrue(B.credit_card_frame(credit_drawing()))
        self.assertTrue(B.credit_card_frame(silhouette_card()))
        self.assertTrue(B.credit_card_frame(np.zeros((90, 160, 3), np.uint8)))

    def test_real_footage_not_flagged(self):
        self.assertFalse(B.credit_card_frame(scene_frame()))
        self.assertFalse(B.credit_card_frame(scene_frame(muted=True)))


class SourceShots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.src = os.path.join(cls.d, "src.mp4")
        write_video(cls.src, [(scene_frame(1), 3), (scene_frame(2), 3), (silhouette_card(), 2),
                              (credit_drawing(1), 4), (credit_drawing(2), 4)])

    def test_source_shot_check(self):
        self.assertFalse(B.shot_credit_card(self.src, 1.0, 1.0))
        self.assertFalse(B.shot_credit_card(self.src, 4.0, 1.0))
        self.assertTrue(B.shot_credit_card(self.src, 6.2, 1.0))
        self.assertTrue(B.shot_credit_card(self.src, 9.0, 1.5))
        self.assertTrue(B.shot_credit_card(self.src, 13.0, 1.5))


class RenderedMontage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()

    def _canvas(self, name, montage_parts):
        path = os.path.join(self.d, name)
        parts = [(scene_frame(3), 4.0)] + montage_parts
        raw = b""
        for f, s in parts:
            pic = np.repeat(np.repeat(f, 2, axis=0), 2, axis=1)
            cv = np.full((640, 320, 3), 90, np.uint8)
            cv[230:410, :] = pic
            raw += cv.tobytes() * int(round(s * 10))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "320x640", "-r", "10",
                        "-i", "-", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", path], input=raw, check=True)
        return path

    box = [0, 1380, 2160, 1080]

    def test_montage_with_credits_is_caught(self):
        p = self._canvas("bad.mp4", [(credit_drawing(1), 3.0), (scene_frame(4), 0.6), (credit_drawing(2), 3.0)])
        n = B.montage_credits_in_render(p, 4.0, 10.6, self.box)
        self.assertIsNotNone(n); self.assertGreater(n, 0)

    def test_clean_montage_passes(self):
        p = self._canvas("good.mp4", [(scene_frame(4), 3.0), (scene_frame(5), 3.0)])
        self.assertEqual(B.montage_credits_in_render(p, 4.0, 10.0, self.box), 0)

    def test_dialogue_part_not_checked_as_montage(self):
        p = self._canvas("bad2.mp4", [(credit_drawing(1), 4.0)])
        self.assertEqual(B.montage_credits_in_render(p, 0.0, 3.9, self.box), 0)


class GeminiVisionCreditsAndRepair(unittest.TestCase):
    def setUp(self):
        A.reset()
        self.tmp = tempfile.mkdtemp()
        self.old_work = B.WORK
        B.WORK = self.tmp
        B.QA.clear()

    def tearDown(self):
        B.WORK = self.old_work

    def test_prompts_explicitly_cover_colourful_and_over_footage_credits(self):
        vp = A.vision_prompt([0, 1, 2], "dramatic finale", has_ref=True)
        rp = A.review_edit_prompt([0], [0, 1], [0, 1], "test edit")
        fp = A.final_video_prompt([0], [0, 1], "test edit")
        for p in (vp, rp, fp):
            low = p.lower()
            self.assertIn("colourful", low)
            self.assertIn("overlaid directly on live-action footage", low)
            self.assertIn("title card", low)

    def test_shot_strip_and_tagged_sheet(self):
        p1 = make_dummy_jpg(os.path.join(self.tmp, "f1.jpg"), (200, 40, 40))
        p2 = make_dummy_jpg(os.path.join(self.tmp, "f2.jpg"), (40, 200, 40))
        p3 = make_dummy_jpg(os.path.join(self.tmp, "f3.jpg"), (40, 40, 200))
        strip = A.make_shot_strip([p1, p2, p3], os.path.join(self.tmp, "strip.jpg"))
        self.assertTrue(os.path.exists(strip))
        sheet = A.make_tagged_sheet([("D0", p1), ("M0", strip), ("R0", p2)], os.path.join(self.tmp, "sheet.jpg"))
        self.assertTrue(os.path.exists(sheet))

    def test_review_edit_with_vision_parses_replacements(self):
        p1 = make_dummy_jpg(os.path.join(self.tmp, "d0.jpg"))
        p2 = make_dummy_jpg(os.path.join(self.tmp, "m0.jpg"))
        p3 = make_dummy_jpg(os.path.join(self.tmp, "m1.jpg"))
        p4 = make_dummy_jpg(os.path.join(self.tmp, "r0.jpg"))
        p5 = make_dummy_jpg(os.path.join(self.tmp, "r1.jpg"))

        def fake_post(url, body, headers):
            ans = {"follows_plan": True, "bad_montage": ["M1"], "replacements": {"M1": "R0"}, "clean_replacements": [0, 1]}
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(ans)}]}}]})

        res = A.review_edit_with_vision(
            [(0, p1)], [(0, p2), (1, p3)], [(0, p4), (1, p5)],
            plan_summary="press event reveal",
            env={"GEMINI_API_KEY": "k1"}, post=fake_post,
            sheet_path=os.path.join(self.tmp, "er.jpg")
        )
        self.assertIsNotNone(res)
        self.assertTrue(res["follows_plan"])
        self.assertEqual(res["bad_montage"], [1])
        self.assertEqual(res["replacements"], {1: 0})
        self.assertEqual(res["clean_replacements"], [0, 1])

    def test_verify_final_video_with_vision_flags_bad_beat(self):
        p1 = make_dummy_jpg(os.path.join(self.tmp, "fd0.jpg"))
        p2 = make_dummy_jpg(os.path.join(self.tmp, "fm0.jpg"))
        p3 = make_dummy_jpg(os.path.join(self.tmp, "fm1.jpg"))

        def fake_post(url, body, headers):
            ans = {"ok": False, "follows_plan": True, "bad_montage": [1]}
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(ans)}]}}]})

        res = A.verify_final_video_with_vision(
            [(0, p1)], [(0, p2), (1, p3)], plan_summary="finale",
            env={"GEMINI_API_KEY": "k1"}, post=fake_post,
            sheet_path=os.path.join(self.tmp, "fv.jpg")
        )
        self.assertIsNotNone(res)
        self.assertFalse(res["ok"])
        self.assertEqual(res["bad_montage"], [1])

    def test_collect_montage_replacements_prefers_same_scene_before_credits(self):
        # Dialogue ends at 7034, credits start at 7035, planned montage was 7037..7046
        lock_win = (0, 6953.0, 7106.0, 6878.0, 7166.0)
        used_iv = [(0, 6997.0, 7035.0)]
        cands = B.collect_montage_replacements(
            0, 1.3, lock_win, used_iv,
            safe_fn=lambda k: (90.0, 6650.0),
            src_len_fn=lambda p: 7560.0,
            srcs={0: "dummy.mp4"},
            avoid_ts=[7037.0, 7038.0, 7040.0, 7041.0, 7043.0, 7044.0, 7046.0],
            limit=6, round_idx=0,
            credit_check=lambda p, t, d: t >= 7035.0,
        )
        self.assertEqual(len(cands), 6)
        # All replacements must be clean footage BEFORE the credits and inside the same scene window
        for k, t in cands:
            self.assertEqual(k, 0)
            self.assertLess(t, 6997.0)
            self.assertGreaterEqual(t, 6758.0)

    def test_prejoin_review_replaces_credit_beats_without_skipping(self):
        # 3 montage beats all landed in colourful end credits (>= 7035); Gemini replaces all 3 from same scene
        lock_win = (0, 6953.0, 7106.0, 6878.0, 7166.0)
        used_iv = [(0, 6997.0, 7035.0)]
        d_beats = [{"path": "d0.mp4", "t0": 0.0, "t1": 15.0, "dur": 15.0}]
        m_beats = [
            {"seg_idx": 1, "j": 0, "k": 0, "t": 7037.0, "d": 1.3, "t0": 15.0, "t1": 16.3, "path": "m0.mp4"},
            {"seg_idx": 2, "j": 1, "k": 0, "t": 7039.0, "d": 1.3, "t0": 16.3, "t1": 17.6, "path": "m1.mp4"},
            {"seg_idx": 3, "j": 2, "k": 0, "t": 7041.0, "d": 1.3, "t0": 17.6, "t1": 18.9, "path": "m2.mp4"},
        ]
        recuts = []

        def fake_strip(src, t, d, out, **kw):
            return make_dummy_jpg(out)

        rev_calls = [0]
        def fake_review(d_fr, m_fr, r_fr, summary, sheet_path=None):
            rev_calls[0] += 1
            if rev_calls[0] == 1:
                return {
                    "follows_plan": True,
                    "bad_montage": [0, 1, 2],
                    "replacements": {0: 0, 1: 1, 2: 2},
                    "clean_replacements": [0, 1, 2, 3, 4],
                    "model": "test-vision",
                }
            return {
                "follows_plan": True,
                "bad_montage": [],
                "replacements": {},
                "clean_replacements": [0],
                "model": "test-vision",
            }

        def fake_recut(mb, nk, nt):
            recuts.append((mb["j"], nk, nt))
            mb["k"] = nk; mb["t"] = nt
            used_iv.append((nk, nt, nt + mb["d"]))

        res = B.gemini_review_and_repair_montage(
            {}, {0: "src.mp4"}, d_beats, m_beats, lock_win, used_iv,
            safe_fn=lambda k: (90.0, 6650.0), src_len_fn=lambda p: 7560.0,
            recut_fn=fake_recut, review=fake_review, extract_strip=fake_strip,
            credit_check=lambda p, t, d: t >= 7035.0,
        )
        self.assertTrue(res["checked"])
        self.assertEqual(res["replaced"], 3)
        self.assertEqual(len(m_beats), 3)            # NO beat skipped
        self.assertEqual(len(recuts), 3)
        for mb in m_beats:
            self.assertLess(mb["t"], 6997.0)         # replaced from same scene BEFORE credits

    def test_postrender_verify_repairs_colourful_credits_and_rerenders(self):
        # Simulate colourful credits / credits over live footage that slipped past local heuristic (render_credit_check=0)
        # Gemini catches beat 1 on the rendered video, replaces it, and re-renders cleanly!
        lock_win = (0, 6953.0, 7106.0, 6878.0, 7166.0)
        used_iv = [(0, 6997.0, 7035.0)]
        d_beats = [{"path": "d0.mp4", "t0": 0.0, "t1": 15.0, "dur": 15.0}]
        m_beats = [
            {"seg_idx": 1, "j": 0, "k": 0, "t": 6980.0, "d": 1.3, "t0": 15.0, "t1": 16.3, "path": "m0.mp4"},
            {"seg_idx": 2, "j": 1, "k": 0, "t": 7040.0, "d": 1.3, "t0": 16.3, "t1": 17.6, "path": "m1.mp4"},
        ]
        rerenders = []
        verify_calls = [0]

        def fake_strip(src, t, d, out, **kw):
            return make_dummy_jpg(out)

        def fake_verify_final(d_fr, m_fr, summary, sheet_path=None):
            verify_calls[0] += 1
            if verify_calls[0] == 1:
                return {"ok": False, "follows_plan": True, "bad_montage": [1], "model": "test-vision"}
            return {"ok": True, "follows_plan": True, "bad_montage": [], "model": "test-vision"}

        def fake_review(d_fr, m_fr, r_fr, summary, sheet_path=None):
            return {"follows_plan": True, "bad_montage": [1], "replacements": {1: 0}, "clean_replacements": [0, 1]}

        def fake_recut(mb, nk, nt):
            mb["k"] = nk; mb["t"] = nt
            used_iv.append((nk, nt, nt + mb["d"]))

        res = B.verify_and_repair_final_video(
            "final.mp4", {}, {0: "src.mp4"}, d_beats, m_beats, lock_win, used_iv,
            safe_fn=lambda k: (90.0, 6650.0), src_len_fn=lambda p: 7560.0,
            box=[0, 1380, 2160, 1080],
            recut_fn=fake_recut, rerender_fn=lambda: rerenders.append(1),
            verify_final=fake_verify_final, review=fake_review, extract_strip=fake_strip,
            credit_check=lambda p, t, d: False,          # local heuristic misses colourful/overlay credits
            render_credit_check=lambda *a: 0,            # local render heuristic misses them too
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["repairs"], 1)
        self.assertEqual(len(rerenders), 1)
        self.assertLess(m_beats[1]["t"], 6997.0)         # replaced from clean scene before credits

    def test_vision_vet_moments_adds_scene_local_cands_near_end_of_film(self):
        # Planned montage is at 7037..7046 (past _safe's 88% cutoff 6650), dialogue ref is at 7015
        seen_cands = []
        def fake_extract(src, t, out):
            seen_cands.append(t)
            return make_dummy_jpg(out)
        def fake_vet(frames, ctx, sheet_path=None, ref_frame=None):
            # Reject every shot in the credits (>= 7035 s), keep clean scene shots before credits
            rej = [i for i, _ in frames if seen_cands[i] >= 7035.0]
            ranked = [i for i, _ in frames if i not in rej]
            return {"reject": rej, "ranked": ranked, "model": "test"}

        moments = [(0, 7037.0), (0, 7039.0), (0, 7041.0)]
        old_keys = os.environ.get("GEMINI_API_KEY")
        os.environ["GEMINI_API_KEY"] = "k1"
        try:
            out = B.vision_vet_moments(
                {}, {0: "src.mp4"}, moments, 6,
                safe=lambda k: (90.0, 6650.0),
                free=lambda k, t, d: not (6998.0 <= t <= 7034.0),
                extract=fake_extract, vet=fake_vet, ref=(0, 7015.0)
            )
        finally:
            if old_keys is None: os.environ.pop("GEMINI_API_KEY", None)
            else: os.environ["GEMINI_API_KEY"] = old_keys
        # Scene-local candidates before 6998 were generated and returned as replacements
        self.assertTrue(any(6880.0 <= t <= 6998.0 for _, t in out), out)
        self.assertFalse(any(t >= 7037.0 for _, t in out), out)


class Wiring(unittest.TestCase):
    def test_build2_wires_prejoin_and_postrender_gemini_repair(self):
        with open(B.__file__) as fh:
            src = fh.read()
        self.assertNotIn("montage_local_pick(k, d, lock_win, used_iv, anchor=anchor, ok=None)", src)
        self.assertIn("gemini_review_and_repair_montage(", src)
        self.assertIn("verify_and_repair_final_video(", src)
        self.assertIn('QA["montage_span"]', src)
        self.assertLess(src.rindex("gemini_review_and_repair_montage("), src.rindex("_join_tl()"))
        self.assertLess(src.index("def _render_final():"), src.rindex("verify_and_repair_final_video("))

    def test_final_qa_does_not_reject_edit_for_montage_credits(self):
        import render as R
        with open(R.__file__) as fh:
            src = fh.read()
        self.assertNotIn('_fail("montagecredits")', src)
        self.assertIn("final_vision_qa", src)

    def test_locked_pick_returns_none_when_scene_has_no_clean_spot(self):
        win = (0, 900.0, 1100.0, 850.0, 1150.0)
        self.assertIsNone(B.montage_local_pick(0, 1.0, win, [], anchor=1000.0, ok=lambda c: False))


if __name__ == "__main__":
    unittest.main()


class NoCleanReplacementStillCutsBeat(unittest.TestCase):
    """When no clean replacement exists, a montage beat is still cut from the nearest unused non-black footage
    of the same scene before the credits (never skipped, edit never cancelled)."""
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.src = os.path.join(cls.d, "src.mp4")
        # 0-20 s scene footage, 20-22 s black, 22-30 s credits
        write_video(cls.src, [(scene_frame(1), 10), (scene_frame(2), 10), (np.zeros((90, 160, 3), np.uint8), 2),
                              (credit_drawing(1), 8)])

    def _pick(self, ref, used, lock_win=(0, 2.0, 29.0, 1.0, 29.5)):
        return B.nearest_nonblack_before(0, 1.3, ref, lock_win, used, lambda k: (0.0, 29.0), lambda p: 30.0, {0: self.src})

    def test_nearest_unused_nonblack_before_credits(self):
        used = [(0, 0.0, 12.0)]
        t = self._pick(25.0, used)
        self.assertIsNotNone(t)
        self.assertLess(t + 1.3, 20.0 + 0.01)          # before the black gap / credits
        self.assertGreaterEqual(t, 12.0)                 # unused
        self.assertFalse(B.spot_is_black(self.src, t, 1.3))
        self.assertGreater(t, 16.0)                      # nearest to the credit spot

    def test_black_gap_is_not_used(self):
        t = self._pick(21.5, [])
        self.assertFalse(B.spot_is_black(self.src, t, 1.3))
        self.assertLessEqual(t + 1.3, 20.05)

    def test_credit_detector_unsure_does_not_block_beat(self):
        # even if every spot were judged credits by the local detector, the fallback ignores that detector
        old = B.shot_credit_card
        try:
            B.shot_credit_card = lambda *a, **k: True
            t = self._pick(26.0, [(0, 0.0, 5.0)])
        finally:
            B.shot_credit_card = old
        self.assertIsNotNone(t)
        self.assertLess(t, 20.0)

    def test_all_footage_used_still_returns_a_beat(self):
        t = self._pick(26.0, [(0, 0.0, 30.0)])
        self.assertIsNotNone(t)
        self.assertFalse(B.spot_is_black(self.src, t, 1.3))

    def test_locked_path_never_returns_none_or_skips(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "build2.py")).read()
        self.assertNotIn("MN:noclean", src)
        self.assertNotIn("_locked_montage_t(j, k, d, t)\n                    if t is None:\n                        continue", src)
        # explicit and spread credit swaps fall back instead of keeping the credit shot when no candidate exists
        self.assertIn("if cands_e:", src)
        self.assertEqual(src.count('log("MN:nearfill")'), 4)
