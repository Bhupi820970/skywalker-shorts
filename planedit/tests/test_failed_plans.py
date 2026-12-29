"""Standalone checks for failed-plan upload, upload dedup, content dedup and stale queued runs.
Run: python3 tests/test_failed_plans.py   (no network, no Telegram, no Drive)."""
import os, sys, json, base64, time, tempfile, io, datetime, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ["DATA_KEY"] = base64.b64encode(b"k" * 32).decode()
import common            # noqa: E402
import plan_queue as pq  # noqa: E402

TMP = tempfile.mkdtemp(prefix="fp_test_")
common.ROOT = TMP
pq.ROOT = TMP
os.makedirs(os.path.join(TMP, "data"), exist_ok=True)
pq.push_state = lambda: None

FAKE_ENV = {"FAILED_PLANS_CHAT_ID": "-100123", "FAILED_PLANS_TOPIC_TGEF": "9",
            "TG_SESSION": "S", "TG_API_ID": "1", "TG_API_HASH": "H"}
SESSION_KEYS = ("TG_SESSION", "TG_API_ID", "TG_API_HASH")

def state():
    return common.load_enc("data/state.enc", {})

def set_state(st):
    common.save_enc("data/state.enc", st)

class FakeClient:
    """Stand-in for the Telethon client: records send_file calls, never touches the network."""
    def __init__(self, entity_fail_first=False, send_error=False, dialogs=None):
        self.calls = []; self.disconnected = False; self.dialogs_loaded = 0
        self.entity_fail_first = entity_fail_first; self.send_error = send_error; self.dialogs = dialogs or []
    async def get_entity(self, cid):
        if self.entity_fail_first and self.dialogs_loaded == 0:
            raise ValueError("Could not find the input entity")
        return ("ENT", cid)
    async def get_dialogs(self):
        self.dialogs_loaded += 1
        return self.dialogs
    async def send_file(self, ent, file, caption=None, reply_to=None, force_document=False):
        if self.send_error: raise RuntimeError("send failed")
        self.calls.append(dict(ent=ent, name=getattr(file, "name", None), data=file.read(), caption=caption,
                               reply_to=reply_to, force_document=force_document, is_bio=isinstance(file, io.BytesIO)))
        return object()
    async def disconnect(self):
        self.disconnected = True

def patch_client(fc):
    async def fake_tg_client():
        return fc
    return mock.patch.object(common, "tg_client", fake_tg_client)

class TelethonUploadTests(unittest.TestCase):
    def test_send_file_to_topic(self):
        fc = FakeClient()
        with mock.patch.dict(os.environ, FAKE_ENV), patch_client(fc),                 mock.patch("urllib.request.urlopen", side_effect=AssertionError("no HTTP allowed")):
            self.assertTrue(pq.upload_failed_plan("p1.json", '{"a":1}', "failed", "qa", 3))
        self.assertEqual(len(fc.calls), 1)
        c = fc.calls[0]
        self.assertEqual(c["ent"], ("ENT", -100123))
        self.assertEqual(c["reply_to"], 9)
        self.assertTrue(c["force_document"]); self.assertTrue(c["is_bio"])
        self.assertEqual(c["name"], "p1.json")
        self.assertEqual(c["data"], b'{"a":1}')
        self.assertIn("IST", c["caption"]); self.assertIn("reason: qa", c["caption"])
        self.assertTrue(fc.disconnected)

    def test_empty_bytes_uploads_txt(self):
        fc = FakeClient()
        with mock.patch.dict(os.environ, FAKE_ENV), patch_client(fc):
            self.assertTrue(pq.upload_failed_plan("p2.json", None, "failed", "fetch", 1))
        self.assertEqual(fc.calls[0]["name"], "p2_failed.txt")
        self.assertIn(b"status: failed", fc.calls[0]["data"])

    def test_topic_unset_or_not_positive(self):
        for topic in ("", "0", "-3", "abc"):
            fc = FakeClient()
            with mock.patch.dict(os.environ, {**FAKE_ENV, "FAILED_PLANS_TOPIC_TGEF": topic}), patch_client(fc):
                self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3), topic)
            self.assertIsNone(fc.calls[0]["reply_to"], topic)

    def test_missing_env_no_crash(self):
        for k in ("FAILED_PLANS_CHAT_ID",) + SESSION_KEYS:
            fc = FakeClient()
            with mock.patch.dict(os.environ, {**FAKE_ENV, k: ""}), patch_client(fc):
                self.assertFalse(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3), k)
            self.assertEqual(fc.calls, [], k)

    def test_send_error_returns_false_and_disconnects(self):
        fc = FakeClient(send_error=True)
        with mock.patch.dict(os.environ, FAKE_ENV), patch_client(fc):
            self.assertFalse(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertTrue(fc.disconnected)

    def test_client_error_returns_false(self):
        async def boom(): raise RuntimeError("tg not authorized")
        with mock.patch.dict(os.environ, FAKE_ENV), mock.patch.object(common, "tg_client", boom):
            self.assertFalse(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))

    def test_entity_resolved_after_loading_dialogs(self):
        fc = FakeClient(entity_fail_first=True)
        with mock.patch.dict(os.environ, FAKE_ENV), patch_client(fc):
            self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertEqual(fc.dialogs_loaded, 1)
        self.assertEqual(fc.calls[0]["ent"], ("ENT", -100123))

    def test_entity_matched_by_id_in_dialogs(self):
        try:
            from telethon import utils
            from telethon.tl import types
        except ImportError:
            self.skipTest("telethon not installed")
        ch = types.Channel(id=123, title="x", photo=types.ChatPhotoEmpty(), date=None, megagroup=True, access_hash=5)
        self.assertEqual(utils.get_peer_id(ch), -1000000000123)
        class D: entity = ch
        class NeverClient(FakeClient):
            async def get_entity(self, cid): raise ValueError("unknown")
        fc = NeverClient(dialogs=[D()])
        with mock.patch.dict(os.environ, {**FAKE_ENV, "FAILED_PLANS_CHAT_ID": "-1000000000123"}), patch_client(fc):
            self.assertTrue(pq.upload_failed_plan("p.json", "{}", "failed", "qa", 3))
        self.assertIs(fc.calls[0]["ent"], ch)

class FpSentTests(unittest.TestCase):
    def test_upload_once_and_retry_only_upload(self):
        set_state({"plans": {}})
        calls = []
        results = [False, True, True]
        def fake_upload(name, raw, status, reason, attempts):
            calls.append((name, raw)); return results.pop(0)
        with mock.patch.dict(os.environ, FAKE_ENV), mock.patch.object(pq, "upload_failed_plan", fake_upload):
            pq.mark_final_failure("id1", "p1.json", '{"a":1}', "failed", "qa", 3)
            e = state()["plans"]["id1"]
            self.assertFalse(e.get("fp_sent", False)); self.assertTrue(e["fp_pending"])
            # next run: upload fails? first call already failed; sweep retries only upload
            pq.sweep_failed_uploads(None, [{"id": "id1", "name": "p1.json"}])
            e = state()["plans"]["id1"]
            self.assertTrue(e["fp_sent"]); self.assertFalse(e["fp_pending"])
            # later sweeps / repeated final failure: never uploaded again
            pq.sweep_failed_uploads(None, [])
            pq.mark_final_failure("id1", "p1.json", '{"a":1}', "failed", "qa", 3)
            pq.sweep_failed_uploads(None, [])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "p1.json")

    def test_stuck_running_flipped_to_failed(self):
        set_state({"plans": {"s1": {"status": "running", "attempts": 3, "mt": "x"},
                             "s2": {"status": "running", "attempts": 1, "mt": "x"}}})
        with mock.patch.dict(os.environ, FAKE_ENV), mock.patch.object(pq, "upload_failed_plan", lambda *a: True):
            pq.sweep_failed_uploads(None, [{"id": "s1", "name": "s1.json"}])
        p = state()["plans"]
        self.assertEqual(p["s1"]["status"], "failed"); self.assertTrue(p["s1"]["fp_sent"])
        self.assertEqual(p["s2"]["status"], "running")

    def test_transient_retry_not_uploaded(self):
        set_state({"plans": {"r1": {"status": "retry", "attempts": 1, "reason": "auth"}}})
        with mock.patch.object(pq, "upload_failed_plan", side_effect=AssertionError("should not upload")):
            pq.sweep_failed_uploads(None, [])

class ContentDedupTests(unittest.TestCase):
    def test_same_name_and_hash_other_id(self):
        sha = pq.sha_of('{"m":1}')
        st = {"plans": {"old": {"status": "done", "name": "song.json", "sha256": sha},
                        "bad": {"status": "failed", "name": "bad.json", "sha256": pq.sha_of("zz")}}}
        self.assertTrue(pq.content_dup(st, {"id": "new", "name": "song.json"}, sha))
        self.assertTrue(pq.content_dup(st, {"id": "new2", "name": "bad.json"}, pq.sha_of("zz")))
        self.assertFalse(pq.content_dup(st, {"id": "old", "name": "song.json"}, sha))          # same id
        self.assertFalse(pq.content_dup(st, {"id": "new", "name": "other.json"}, sha))         # different name
        self.assertFalse(pq.content_dup(st, {"id": "new", "name": "song.json"}, pq.sha_of("q"))) # different bytes

    def test_non_final_entries_do_not_count(self):
        sha = pq.sha_of("a")
        for status in ("retry", "running", "skipped"):
            st = {"plans": {"o": {"status": status, "name": "n.json", "sha256": sha}}}
            self.assertFalse(pq.content_dup(st, {"id": "n", "name": "n.json"}, sha), status)

    def test_sha_stable_str_bytes(self):
        self.assertEqual(pq.sha_of("abc"), pq.sha_of(b"abc"))

class BusyRunTests(unittest.TestCase):
    def iso(self, age):
        return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_stale_queued_ignored(self):
        self.assertFalse(pq.run_counts_busy({"id": 1, "created_at": self.iso(20 * 3600)}, "me", "queued"))
        self.assertFalse(pq.run_counts_busy({"id": 1, "created_at": self.iso(2 * 3600 + 60)}, "me", "queued"))

    def test_fresh_queued_busy(self):
        self.assertTrue(pq.run_counts_busy({"id": 1, "created_at": self.iso(600)}, "me", "queued"))

    def test_in_progress_always_busy(self):
        self.assertTrue(pq.run_counts_busy({"id": 1, "created_at": self.iso(20 * 3600)}, "me", "in_progress"))
        self.assertTrue(pq.run_counts_busy({"id": 1, "created_at": self.iso(20 * 3600)}, "me", "waiting"))

    def test_self_not_busy(self):
        self.assertFalse(pq.run_counts_busy({"id": 7, "created_at": self.iso(10)}, "7", "in_progress"))

    def test_unknown_age_busy(self):
        self.assertTrue(pq.run_counts_busy({"id": 1}, "me", "queued"))

if __name__ == "__main__":
    unittest.main(verbosity=2)

