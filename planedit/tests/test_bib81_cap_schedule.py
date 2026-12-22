"""Daily bot-search cap never blocks vault-first pickup; auto-pickup has a backup trigger. No network."""
import datetime, os, sys, types, unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATA_KEY", "x")
import plan_queue as PQ  # noqa: E402


class CapDayCheck(unittest.TestCase):
    def _check(self, event):
        today = datetime.date.today().isoformat()
        fake_common = types.ModuleType("common")
        fake_common.load_enc = lambda rel, default: {"cap_day": today, "plans": {}}
        outs = []
        files = [{"id": "a", "name": "plan_a.json", "mt": "2026-12-22T00:00:00Z", "ct": "2026-12-22T00:00:00Z"}]
        with mock.patch.dict(sys.modules, {"common": fake_common}), \
             mock.patch.dict(os.environ, {"EVENT_NAME": event, "PLAN_BLOB": ""}), \
             mock.patch.object(PQ, "other_active_runs", lambda: 0), \
             mock.patch.object(PQ, "list_drive", lambda: (None, files)), \
             mock.patch.object(PQ, "pending_failed_uploads", lambda st: []), \
             mock.patch.object(PQ, "set_output", lambda v: outs.append(v)):
            PQ.check()
        return outs

    def test_scheduled_run_not_skipped_on_capped_day(self):
        self.assertEqual(self._check("schedule"), [1])

    def test_backup_trigger_not_skipped_on_capped_day(self):
        self.assertEqual(self._check("workflow_run"), [1])


class CapDoesNotHaltQueue(unittest.TestCase):
    def test_cap_branch_continues(self):
        src = open(os.path.join(ROOT, "scripts", "plan_queue.py")).read()
        i = src.index('elif cap:')
        block = src[i:src.index("else:", i)]
        self.assertNotIn("halted = True", block)
        self.assertNotIn("if auth or cap: halted", src)

    def test_capped_plan_stays_retryable(self):
        st = {"plans": {"a": {"mt": "m", "status": "retry", "attempts": 0, "reason": "cap"}}}
        f = {"id": "a", "name": "plan_a.json", "mt": "m", "ct": "c"}
        self.assertEqual([x["id"] for x in PQ.unprocessed(st, [f])], ["a"])


class AutoPickupTriggers(unittest.TestCase):
    def test_workflow_has_schedule_and_publish_backup(self):
        wf = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        self.assertIn("schedule:", wf)
        self.assertIn("workflow_run:", wf)
        self.assertIn('workflows: ["publish"]', wf)
        self.assertIn("group: skywalker-telegram", wf)   # still one Telegram worker at a time


if __name__ == "__main__":
    unittest.main()
