"""Montage lock: planned montage shots of one scene stay, fillers come only from the same scene window."""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import build2 as B  # noqa: E402


def run_montage(planned, n_grid, dlg, d=0.8, bad=(), vetted=None, safe=(90.0, 6000.0)):
    """Mirror of the locked montage loop in build(): returns the source seconds chosen for each grid shot."""
    win = B.montage_lock_window(planned, dlg, safe)
    moments = B.montage_relock(planned, vetted if vetted is not None else planned, win) if win else list(planned)
    used = [(k, a, b) for k, a, b in dlg]
    out = []
    for j in range(n_grid):
        k, t = moments[j % len(moments)]
        ok = lambda c: not any(abs(c - x) < 0.6 for x in bad)
        free = lambda c: not any(kk == k and c < b + B.LOCK_GAP and c + d > a - B.LOCK_GAP for kk, a, b in used)
        if j < len(moments) and win[3] <= t <= win[4] - d and free(t) and ok(t):
            pick = t
        else:
            anchor = t if (j < len(moments) and win[3] <= t <= win[4]) else planned[j % len(planned)][1]
            pick = B.montage_local_pick(k, d, win, used, anchor=anchor, ok=ok)
            if pick is None:
                pick = B.montage_local_pick(k, d, win, used, anchor=anchor, ok=None)
        out.append(pick); used.append((k, pick, pick + d))
    return win, out


class MontageLock(unittest.TestCase):
    planned = [(0, 1000.0), (0, 1006.0), (0, 1013.0), (0, 1020.0), (0, 1052.0), (0, 1060.0), (0, 1067.0)]
    dlg = [(0, 1024.0, 1046.0)]

    def test_scene_window_detected_only_for_one_scene(self):
        w = B.montage_lock_window(self.planned, self.dlg)
        self.assertIsNotNone(w)
        self.assertLessEqual(w[1], 1000.0 - 45.0 + 0.01); self.assertGreaterEqual(w[2], 1067.0 + 60.0 - 0.01)
        spread = [(0, 300.0), (0, 1500.0), (0, 3000.0), (0, 4500.0)]
        self.assertIsNone(B.montage_lock_window(spread, [(0, 1700.0, 1720.0)]))
        self.assertIsNone(B.montage_lock_window([(0, 100.0), (1, 110.0)]))

    def test_vision_rejections_do_not_replace_planned_shots_with_distant_ones(self):
        # vision dropped planned shots and offered extras from far away in the film
        vetted = [(0, 1000.0), (0, 1020.0), (0, 1060.0), (0, 3000.0), (0, 5200.0), (0, 1040.0)]
        win, out = run_montage(self.planned, 7, self.dlg, vetted=vetted)
        for _, t in self.planned:
            self.assertIn(t, out)
        self.assertTrue(all(win[3] <= t <= win[4] for t in out), out)

    def test_fillers_for_extra_grid_shots_stay_in_scene(self):
        win, out = run_montage(self.planned, 15, self.dlg)
        self.assertEqual(len(out), 15)
        self.assertEqual(out[:7], [t for _, t in self.planned])
        for t in out:
            self.assertTrue(win[3] <= t <= win[4], (t, win))
        # no repeats / overlaps
        s = sorted(out)
        for a, b in zip(s, s[1:]):
            self.assertGreaterEqual(b - a, 0.8 - 1e-6)
        # never inside the dialogue clip already used
        for t in out:
            self.assertFalse(t < 1046.0 + B.LOCK_GAP and t + 0.8 > 1024.0 - B.LOCK_GAP, t)

    def test_unusable_planned_shot_replaced_locally(self):
        win, out = run_montage(self.planned, 12, self.dlg, bad=(1013.0,))
        self.assertNotIn(1013.0, out)
        self.assertLess(abs(out[2] - 1013.0), 30.0)
        for t in out:
            self.assertTrue(win[3] <= t <= win[4], (t, win))

    def test_planned_shot_inside_dialogue_clip_moves_only_within_scene(self):
        planned = [(0, 1030.0), (0, 1050.0), (0, 1058.0)]
        win, out = run_montage(planned, 6, self.dlg)
        self.assertNotIn(1030.0, out)
        for t in out:
            self.assertTrue(win[3] <= t <= win[4], (t, win))

    def test_build_wires_lock_before_whole_film_spread(self):
        with open(B.__file__) as fh: src = fh.read()
        self.assertIn("moments = montage_relock(planned_moments, moments, lock_win)", src)
        self.assertLess(src.index("if lock_win and lock_win[0] == k:"),
                        src.index("moments used up: spread fresh unique picks"))
        self.assertIn("if mon_it and not music_only and not explicit and not plan.get(\"exact_cuts\"):", src)


if __name__ == "__main__":
    unittest.main()
