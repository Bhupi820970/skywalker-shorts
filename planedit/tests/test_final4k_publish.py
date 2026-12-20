"""BiBi Dec 20: Final 4K channel -> YouTube Shorts publisher. Never posts a video twice, never posts the old demo
edits, builds a clean title / description / tags from the Telegram caption.
Run: python3 -m pytest -q tests/test_final4k_publish.py   (no network, no Telegram, no YouTube)."""
import os, sys, unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import final4k_publish as P  # noqa: E402

SINCE = datetime(2026, 12, 20, 16, 0, tzinfo=timezone.utc)


def msg(i, minutes, video=True, caption=""):
    d = SINCE + timedelta(minutes=minutes)
    doc = NS(mime_type="video/mp4") if video else NS(mime_type="image/jpeg")
    return NS(id=i, date=d, video=None, document=doc, message=caption)


class Meta(unittest.TestCase):
    def test_caption_with_title_and_tags(self):
        m = P.meta_from_caption("He Never Misses\n\nOne line. One shot.\n\n#movieedit #sigma #legend")
        self.assertEqual(m["title"], "He Never Misses #Shorts")
        self.assertIn("One line. One shot.", m["description"])
        self.assertEqual(m["tags"][:3], ["movieedit", "sigma", "legend"])
        self.assertIn("Shorts", m["tags"])
        self.assertEqual(len(m["tags"]), len({t.lower() for t in m["tags"]}))

    def test_random_tag_only_caption(self):
        m = P.meta_from_caption("#1a2b3c4d")
        self.assertEqual(m["title"], P.DEFAULT_TITLE + " #Shorts")
        self.assertNotIn("1a2b3c4d", m["description"])

    def test_long_title_capped(self):
        m = P.meta_from_caption("x" * 150)
        self.assertLessEqual(len(m["title"]), 100)


class NoDoublePost(unittest.TestCase):
    def test_oldest_unposted_video_after_cutoff(self):
        msgs = [msg(5, -30), msg(7, 10, video=False), msg(9, 20), msg(8, 15)]
        self.assertEqual(P.pick_next(msgs, {}, SINCE).id, 8)

    def test_posted_never_again(self):
        now = SINCE + timedelta(hours=1)
        st = P.mark_posted({}, 8, "vid1", now)
        msgs = [msg(8, 15), msg(9, 20)]
        self.assertEqual(P.pick_next(msgs, st, SINCE).id, 9)
        st = P.mark_posted(st, 9, "vid2", now)
        self.assertIsNone(P.pick_next(msgs, st, SINCE))

    def test_failed_three_times_is_skipped(self):
        st = {}
        for _ in range(P.MAX_FAILS):
            st = P.mark_failed(st, 8, "Boom", SINCE)
        self.assertEqual(P.pick_next([msg(8, 15), msg(9, 20)], st, SINCE).id, 9)

    def test_old_demo_edits_never_posted(self):
        self.assertIsNone(P.pick_next([msg(1, -600), msg(2, -1)], {}, SINCE))

    def test_gap_between_posts(self):
        st = P.mark_posted({}, 1, "v", SINCE)
        self.assertFalse(P.gap_ok(st, SINCE + timedelta(minutes=P.MIN_GAP_MIN - 1)))
        self.assertTrue(P.gap_ok(st, SINCE + timedelta(minutes=P.MIN_GAP_MIN)))
        self.assertTrue(P.gap_ok({}, SINCE))


class WorkflowGuards(unittest.TestCase):
    """BiBi Dec 21: publish has its own Telegram login, so it never waits for or skips because of a render."""
    def read(self, name):
        return open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", name)).read()

    def test_publish_has_own_concurrency_group(self):
        pe, pub = self.read("plan-edit.yml"), self.read("publish.yml")
        self.assertIn("concurrency: { group: skywalker-telegram, cancel-in-progress: false }", pe)
        self.assertIn("concurrency: { group: skywalker-publish, cancel-in-progress: false }", pub)
        self.assertNotIn("skywalker-telegram", pub)
        self.assertIn("final4k_publish.py", pub)
        self.assertNotIn("results/*.json", pub)

    def test_publish_not_gated_on_render(self):
        pub = self.read("publish.yml")
        self.assertNotIn("plan-edit.yml/runs", pub)
        self.assertNotIn("needs.gate", pub)
        self.assertNotIn("gate:", pub)
        self.assertIn("TG_PUBLISH_SESSION: ${{ secrets.TG_PUBLISH_SESSION }}", pub)

    def test_own_session_preferred(self):
        old_pub, old_main = os.environ.get("TG_PUBLISH_SESSION"), os.environ.get("TG_SESSION")
        try:
            os.environ["TG_SESSION"] = "shared-placeholder"
            os.environ["TG_PUBLISH_SESSION"] = "own-placeholder"
            self.assertTrue(P.use_publish_session())
            self.assertEqual(os.environ["TG_SESSION"], "own-placeholder")
            os.environ["TG_PUBLISH_SESSION"] = "   "
            self.assertFalse(P.use_publish_session())
            self.assertEqual(os.environ["TG_SESSION"], "own-placeholder")
        finally:
            for k, v in (("TG_PUBLISH_SESSION", old_pub), ("TG_SESSION", old_main)):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
