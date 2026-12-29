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


class AutoContinueLogic(unittest.TestCase):
    def _f(self, fid, mt="2026-12-22T00:00:00Z"):
        return {"id": fid, "name": f"plan_{fid}.json", "mt": mt, "ct": mt}

    def test_continues_after_budget_with_untried_plans(self):
        st = {"plans": {"a": {"mt": "m1", "status": "done", "attempts": 1}}}
        files = [self._f("a", "m1"), self._f("b", "m2")]
        self.assertTrue(PQ.should_continue(st, files, {("a", "m1")}, budget_hit=True))

    def test_continues_when_new_plan_arrives_before_exit(self):
        st = {"plans": {"a": {"mt": "m1", "status": "done", "attempts": 1}}}
        files = [self._f("a", "m1"), self._f("c", "m3")]
        self.assertTrue(PQ.should_continue(st, files, {("a", "m1")}, budget_hit=False))

    def test_stops_when_queue_empty(self):
        st = {"plans": {"a": {"mt": "m1", "status": "done", "attempts": 1}}}
        files = [self._f("a", "m1")]
        self.assertFalse(PQ.should_continue(st, files, {("a", "m1")}, budget_hit=True))

    def test_stops_on_cap_only_remaining_plans_no_loop(self):
        st = {"plans": {"a": {"mt": "m1", "status": "retry", "attempts": 0, "reason": "cap"}}}
        files = [self._f("a", "m1")]
        self.assertFalse(PQ.should_continue(st, files, {("a", "m1")}, budget_hit=False))

    def test_continues_for_bounded_transient_retry(self):
        st = {"plans": {"a": {"mt": "m1", "status": "retry", "attempts": 1, "reason": "fetch"}}}
        files = [self._f("a", "m1")]
        self.assertTrue(PQ.should_continue(st, files, {("a", "m1")}, budget_hit=False))

    def test_stops_on_auth_halt_or_targeted_manual_runs(self):
        st = {"plans": {}}
        files = [self._f("b", "m2")]
        self.assertFalse(PQ.should_continue(st, files, set(), budget_hit=True, halted=True))
        self.assertFalse(PQ.should_continue(st, files, set(), budget_hit=True, has_blob=True))
        self.assertFalse(PQ.should_continue(st, files, set(), budget_hit=True, only_name="b"))
        self.assertFalse(PQ.should_continue(st, files, set(), budget_hit=True, max_items=1))

    def test_workflow_chains_next_run_after_releasing_telegram_lock(self):
        wf = open(os.path.join(os.path.dirname(ROOT), ".github", "workflows", "plan-edit.yml")).read()
        self.assertIn("more_work: ${{ steps.run.outputs.more_work }}", wf)
        cont_idx = wf.index("\n  continue:\n")
        cont = wf[cont_idx:]
        self.assertIn("needs: process", cont)
        self.assertIn("needs.process.outputs.more_work == '1'", cont)
        self.assertIn("actions: write", cont)
        self.assertIn("gh workflow run plan-edit.yml", cont)
        self.assertNotIn("skywalker-telegram", cont)   # runs only after process releases Telegram lock


if __name__ == "__main__":
    unittest.main()
