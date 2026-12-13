from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zoneinfo import ZoneInfo

from planner.agent import CURRENT_REPORT, DayAgent
from planner.journal import RunJournal
from planner.plans import PlanInput, PlanService
from planner.scheduler import UTC, GOAL, CheckScheduler, ScheduleError, utc_instant
from planner.storage import PlannerStore
from test_agent import ScriptedClient, tool_response


class ScheduledCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "planner.sqlite3"
        self.store = PlannerStore(self.path)
        self.store.initialize()
        initial = self.store.read_day(None)
        self.day = date.fromisoformat(initial["day"])
        self.plans = PlanService(self.store)
        self.journal = RunJournal(self.store)
        self.initial = initial
        self.items = [
            {"task_id": task["id"], "start_time": start, "end_time": end}
            for task, (start, end) in zip(initial["tasks"], (
                ("09:00", "10:00"), ("10:30", "11:30"), ("13:00", "14:30"), ("17:00", "17:30"),
            ))
        ]
        self.now = datetime.now(UTC)
        self.start = self.now + timedelta(minutes=1)
        self.local_time = self.start.astimezone(ZoneInfo(self.store.timezone)).replace(tzinfo=None)

    def confirm_initial(self):
        proposal = self.plans.prepare(PlanInput(day=self.day, revision=self.initial["revision"], items=self.items))
        self.assertEqual(self.plans.confirm(proposal["id"])["status"], "verified")
        return proposal

    def scheduler(self, client, store=None):
        store = store or self.store
        plans, journal = PlanService(store), RunJournal(store)
        return CheckScheduler(store, plans, journal, DayAgent(store, plans, journal, client, max_steps=10))

    def run_due(self, scheduler):
        self.assertIsNone(scheduler.claim_due(self.start - timedelta(microseconds=1)))
        run_id, day = scheduler.claim_due(self.start)
        scheduler.agent.run(run_id, day, GOAL, scheduled=True)
        self.assertIsNone(scheduler.claim_due(self.start + timedelta(minutes=2)))
        return scheduler.journal.get(run_id)

    def test_unchanged_plan_yields_report_without_a_proposal(self):
        confirmed = self.confirm_initial()
        before = self.store.read_day(self.day)
        client = ScriptedClient([
            tool_response(("get_tasks", {}), ("get_calendar", {})),
            tool_response(("report_current_plan", {})),
        ])
        scheduler = self.scheduler(client)
        scheduled = scheduler.schedule(self.day, self.local_time)
        self.assertEqual(datetime.fromisoformat(scheduled["starts_at"]), self.start)
        run = self.run_due(scheduler)
        self.assertEqual((run["status"], run["message"]), ("current", CURRENT_REPORT))
        self.assertIsNone(run["proposal"])
        self.assertEqual(run["scheduled_check_id"], scheduled["id"])
        self.assertEqual(run["log"][0]["kind"], "scheduled_start")
        self.assertEqual(self.store.read_day(self.day), before)
        self.assertEqual(self.plans.latest(self.day)["id"], confirmed["id"])
        self.assertEqual(scheduler.list_for_day(self.day)["checks"][0]["message"], CURRENT_REPORT)

    def test_new_urgent_task_requires_proposal_and_approval(self):
        self.confirm_initial()
        client = ScriptedClient([])
        scheduler = self.scheduler(client)
        scheduler.schedule(self.day, self.local_time)
        urgent = self.store.add_task(self.day, "Срочная задача", 60, "urgent", "13:00")
        before = self.store.read_day(self.day)
        revised_items = [
            self.items[0],
            {**self.items[1], "start_time": "13:00", "end_time": "14:00", "reason": "Нужен слот для срочной"},
            {**self.items[2], "start_time": "15:30", "end_time": "17:00", "reason": "Перенос отчёта"},
            self.items[3],
            {"task_id": urgent, "start_time": "10:30", "end_time": "11:30"},
        ]
        client.script = iter([
            tool_response(("get_tasks", {}), ("get_calendar", {})),
            tool_response(("report_current_plan", {})),
            tool_response(("validate_plan", {"items": revised_items})),
            tool_response(("prepare_changes", {"items": revised_items, "summary": "Добавлена срочная задача"})),
        ])
        run = self.run_due(scheduler)
        self.assertEqual(run["status"], "prepared")
        messages = client.requests[2]
        review_error = json.loads(messages[-1]["content"])
        self.assertEqual(review_error["code"], "review_required")
        self.assertEqual(review_error["review"]["added_task_ids"], [urgent])
        self.assertEqual(self.store.read_day(self.day), before)
        self.assertEqual(scheduler.agent.save_approved_plan(run["proposal_id"])["status"], "verified")
        saved = self.store.read_day(self.day)
        self.assertEqual(saved["events"], before["events"])
        self.assertEqual(len(saved["placements"]), 5)
        self.assertEqual(next(slot["end_time"] for slot in saved["placements"] if slot["task_id"] == urgent), "11:30")

    def test_waiting_job_survives_restart_and_is_claimed_once_under_contention(self):
        self.confirm_initial()
        scheduler = self.scheduler(ScriptedClient([]))
        job = scheduler.schedule(self.day, self.local_time)
        self.assertEqual(scheduler.schedule(self.day, self.local_time)["id"], job["id"])
        reopened = PlannerStore(self.path)
        reopened.initialize()
        RunJournal(reopened).recover()
        restored = self.scheduler(ScriptedClient([]), store=reopened)
        self.assertEqual(restored.list_for_day(self.day)["checks"][0]["status"], "waiting")
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(restored.claim_due, [self.start + timedelta(minutes=2)] * 4))
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.assertEqual(len(restored.journal.list_for_day(self.day)), 1)
        restored.journal.recover()
        self.assertIsNone(restored.claim_due(self.start + timedelta(minutes=3)))
        self.assertEqual(restored.list_for_day(self.day)["checks"][0]["status"], "interrupted")

    def test_rejects_past_time_and_requires_verified_plan(self):
        scheduler = self.scheduler(ScriptedClient([]))
        with self.assertRaises(ScheduleError) as error:
            scheduler.schedule(self.day, self.local_time)
        self.assertEqual(error.exception.code, "no_verified_plan")
        self.confirm_initial()
        with self.assertRaises(ScheduleError) as error:
            scheduler.schedule(self.day, self.local_time - timedelta(minutes=2))
        self.assertEqual(error.exception.code, "past_time")

    def test_report_rechecks_database_after_model_reads(self):
        self.confirm_initial()
        store = self.store
        day = self.day

        class ChangingClient(ScriptedClient):
            def complete(self, messages, tools):
                if len(self.requests) == 1:
                    store.add_task(day, "Появилась во время проверки", 30, "urgent", "13:00")
                return super().complete(messages, tools)

        client = ChangingClient([
            tool_response(("get_tasks", {}), ("get_calendar", {})),
            tool_response(("report_current_plan", {})),
            {"role": "assistant", "content": "Нужно перечитать данные"},
        ])
        scheduler = self.scheduler(client)
        scheduler.schedule(self.day, self.local_time)
        run = self.run_due(scheduler)
        self.assertNotEqual(run["status"], "current")
        self.assertEqual(json.loads(client.requests[-1][-1]["content"])["code"], "stale")

    def test_legacy_confirmed_plan_can_be_reviewed_without_migration(self):
        proposal = self.confirm_initial()
        with self.store.connect() as connection:
            row = connection.execute("SELECT payload FROM proposals WHERE id = ?", (proposal["id"],)).fetchone()
            legacy = json.loads(row["payload"])
            legacy.pop("source_tasks")
            connection.execute("UPDATE proposals SET payload = ? WHERE id = ?", (json.dumps(legacy), proposal["id"]))
        self.assertTrue(self.plans.review_day(self.day)[1]["current"])
        with self.store.connect() as connection:
            connection.execute("UPDATE tasks SET priority = 'urgent' WHERE id = ?", (self.items[0]["task_id"],))
        self.assertFalse(self.plans.review_day(self.day)[1]["current"])

    def test_ambiguous_and_skipped_local_times_are_rejected(self):
        for local_time in (datetime(2026, 11, 1, 1, 30), datetime(2026, 3, 8, 2, 30)):
            with self.assertRaises(ScheduleError) as error:
                utc_instant(local_time, "America/New_York")
            self.assertEqual(error.exception.code, "ambiguous_time")
