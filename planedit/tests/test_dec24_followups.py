"""Checks for failed-plans title lookup, cache channel fallback, and the final credits/intro guard."""
import os, sys, io, base64, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", base64.b64encode(b"k" * 32).decode())
import common            # noqa: E402
import plan_queue as pq  # noqa: E402
import vault_cache as VC  # noqa: E402
import build2 as B       # noqa: E402
import numpy as np       # noqa: E402

SESSION = {"TG_SESSION": "S", "TG_API_ID": "1", "TG_API_HASH": "H", "FAILED_PLANS_CHAT_ID": "", "FAILED_PLANS_TOPIC_TGEF": ""}


class Ent:
    def __init__(self, forum=False):
        self.forum = forum


class Dlg:
    def __init__(self, name, forum=False, group=True, channel=True):
        self.name = name; self.entity = Ent(forum); self.is_group = group; self.is_channel = channel


class Topic:
    def __init__(self, id, title):
        self.id = id; self.title = title


class Res:
    def __init__(self, topics):
        self.topics = topics


class Client:
    def __init__(self, dialogs, topics=()):
        self.dialogs = dialogs; self.topics = list(topics); self.calls = []; self.disconnected = False
    async def iter_dialogs(self):
        for d in self.dialogs:
            yield d
    async def get_dialogs(self):
        return self.dialogs
    async def get_entity(self, cid):
        return ("ENT", cid)
    async def __call__(self, req):
        return Res(self.topics)
    async def send_file(self, ent, file, caption=None, reply_to=None, force_document=False):
        self.calls.append(dict(ent=ent, reply_to=reply_to, name=getattr(file, "name", None)))
    async def disconnect(self):
        self.disconnected = True


def patch_client(fc):
    async def fake():
        return fc
    return mock.patch.object(common, "tg_client", fake)


class FailedPlansByTitle(unittest.TestCase):
    def test_no_chat_id_finds_forum_and_repo_topic(self):
        forum = Dlg("Failed Plans", forum=True)
        fc = Client([Dlg("Something"), Dlg("Failed Plans", forum=False, channel=False), forum],
                    [Topic(1, "General"), Topic(7, "Skywalker"), Topic(8, "Other")])
        with mock.patch.dict(os.environ, SESSION), patch_client(fc):
            self.assertTrue(pq.fp_configured())
            self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertEqual(len(fc.calls), 1)
        self.assertIs(fc.calls[0]["ent"], forum.entity)
        self.assertEqual(fc.calls[0]["reply_to"], 7)

    def test_no_repo_topic_uses_general(self):
        forum = Dlg(" failed   PLANS ", forum=True)
        fc = Client([forum], [Topic(1, "General"), Topic(8, "Other")])
        with mock.patch.dict(os.environ, SESSION), patch_client(fc):
            self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertIsNone(fc.calls[0]["reply_to"])

    def test_forum_missing_sends_nothing(self):
        fc = Client([Dlg("Elsewhere", forum=True)])
        with mock.patch.dict(os.environ, SESSION), patch_client(fc):
            self.assertFalse(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertEqual(fc.calls, [])

    def test_missing_session_still_off(self):
        fc = Client([Dlg("Failed Plans", forum=True)])
        with mock.patch.dict(os.environ, {**SESSION, "TG_SESSION": ""}), patch_client(fc):
            self.assertFalse(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertEqual(fc.calls, [])

    def test_chat_id_still_used_when_set(self):
        fc = Client([])
        with mock.patch.dict(os.environ, {**SESSION, "FAILED_PLANS_CHAT_ID": "-100123", "FAILED_PLANS_TOPIC_TGEF": "9"}), patch_client(fc):
            self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertEqual(fc.calls[0]["ent"], ("ENT", -100123))
        self.assertEqual(fc.calls[0]["reply_to"], 9)


class CacheChannelLookup(unittest.IsolatedAsyncioTestCase):
    async def test_fallback_real_name_case_insensitive(self):
        real = Dlg("edit_data_vault", forum=True)
        fc = Client([Dlg("Other"), real])
        with mock.patch.object(VC, "VAULT", "Skywalker_Edit_Data"):
            self.assertIs(await VC._vault(fc), real.entity)

    async def test_configured_name_wins(self):
        a = Dlg("Skywalker_Edit_Data", forum=True); b = Dlg("Edit_Data_Vault", forum=True)
        with mock.patch.object(VC, "VAULT", "Skywalker_Edit_Data"):
            self.assertIs(await VC._vault(Client([b, a])), a.entity)

    async def test_none_when_absent_and_never_creates(self):
        self.assertIsNone(await VC._vault(Client([Dlg("Other")])))
        src = open(VC.__file__).read()
        self.assertNotIn("CreateChannelRequest", src)


class CreditsGuard(unittest.TestCase):
    def test_flat_card_detected_dark_scene_not(self):
        card = np.zeros((90, 160, 3), np.uint8); card[:] = (20, 20, 20); card[40:46, 50:110] = 230
        self.assertTrue(B._title_card_frame(card))
        rng = np.random.default_rng(3)
        dark = np.clip(rng.normal(35, 18, (90, 160, 3)), 0, 255).astype(np.uint8)
        dark[..., 0] = np.clip(dark[..., 0].astype(int) + 40, 0, 255)     # coloured dark scene
        self.assertFalse(B._title_card_frame(dark))
        self.assertFalse(B.credit_card_frame(dark))

    def test_speech_over_music_is_3_6(self):
        self.assertEqual(B.SPEECH_OVER_MUSIC_DB, 3.6)

    def test_guard_replaces_bad_montage_then_passes(self):
        state = {"bad": True}
        mb = {"k": 0, "t": 500.0, "d": 1.0, "t0": 10.0, "t1": 11.0}
        calls = []
        def fake_bad(path, t0, t1, box, src_t=None, safe=None):
            return state["bad"] and src_t == 500.0
        def recut(mb_, nk, nt):
            mb_["t"] = nt; calls.append(nt)
        def rerender():
            state["bad"] = False
        with mock.patch.object(B, "beat_is_bad", fake_bad), \
             mock.patch.object(B, "collect_montage_replacements", lambda *a, **k: [(0, 520.0)]), \
             mock.patch.object(B, "shot_credit_card", lambda *a, **k: False), \
             mock.patch.object(B, "spot_is_black", lambda *a, **k: False):
            out = B.guard_final_footage("x.mp4", {}, {0: "s"}, [], [mb], None, [], lambda k: (90.0, 5000.0),
                                        lambda s: 6000.0, None, recut, rerender)
        self.assertEqual(calls, [520.0])
        self.assertEqual(out["replaced"], 1)

    def test_guard_fails_when_no_replacement(self):
        mb = {"k": 0, "t": 500.0, "d": 1.0, "t0": 10.0, "t1": 11.0}
        with mock.patch.object(B, "beat_is_bad", lambda *a, **k: True), \
             mock.patch.object(B, "collect_montage_replacements", lambda *a, **k: []):
            with self.assertRaises(RuntimeError) as cm:
                B.guard_final_footage("x.mp4", {}, {0: "s"}, [], [mb], None, [], lambda k: (90.0, 5000.0),
                                      lambda s: 6000.0, None, lambda *a: None, lambda: None)
        self.assertIn("credits/intro/trailer footage remains", str(cm.exception))

    def test_guard_fails_bad_dialogue_beat(self):
        db = {"k": 0, "src_t": 300.0, "t0": 0.0, "t1": 5.0}
        with mock.patch.object(B, "beat_is_bad", lambda *a, **k: True):
            with self.assertRaises(RuntimeError):
                B.guard_final_footage("x.mp4", {}, {0: "s"}, [db], [], None, [], lambda k: (90.0, 5000.0),
                                      lambda s: 6000.0, None, lambda *a: None, lambda: None)

    def test_render_maps_credits_code(self):
        import render as R
        src = open(R.__file__).read()
        self.assertIn('"credits" if "credits/intro/trailer footage remains" in em', src)


if __name__ == "__main__":
    unittest.main()
