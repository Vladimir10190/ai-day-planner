from concurrent.futures import ThreadPoolExecutor
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from planner.plans import PlanError, PlanInput, PlanService
from planner.storage import PlannerStore


class PlanTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = PlannerStore(Path(temporary.name) / "planner.sqlite3")
        self.store.initialize()
        self.plans = PlanService(self.store)
        self.initial = self.store.read_day(None)
        self.day = self.initial["day"]
        self.ids = [task["id"] for task in self.initial["tasks"]]
        self.intervals = [("09:00", "10:00"), ("10:30", "11:30"), ("13:00", "14:30"), ("17:00", "17:30")]

    def draft(self, overrides=None):
        items = [
            {"task_id": task_id, "start_time": start, "end_time": end}
            for task_id, (start, end) in zip(self.ids, self.intervals)
        ]
        for index, entry in (overrides or {}).items():
            items[index].update(entry)
        return PlanInput(day=self.day, revision=self.store.read_day(None)["revision"], items=items)

    def test_reject_keeps_calendar_and_closes_proposal(self):
        proposal = self.plans.prepare(self.draft())
        self.assertIsNone(proposal["changes"][0]["before"])
        self.assertEqual(self.store.read_day(None), self.initial)
        self.assertEqual(self.plans.reject(proposal["id"])["status"], "rejected")
        self.assertEqual(self.plans.confirm(proposal["id"])["status"], "rejected")
        self.assertEqual(self.store.read_day(None), self.initial)

    def test_parallel_confirmation_writes_once_and_verifies_a_repeat_read(self):
        proposal = self.plans.prepare(self.draft())
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.plans.confirm, [proposal["id"]] * 4))
        self.assertTrue(all(result["status"] == "verified" for result in results))
        self.assertEqual(results[0]["verification"], {"fixed_events_match": True, "differences": []})
        saved = self.store.read_day(None)
        self.assertEqual(saved["events"], self.initial["events"])
        self.assertEqual(saved["tasks"], self.initial["tasks"])
        self.assertEqual(len(saved["placements"]), len(self.ids))
        self.assertEqual(saved["revision"], self.initial["revision"] + len(self.ids))

    def test_rejects_invalid_or_incomplete_intervals(self):
        for override, code in [
            ({"start_time": "08:30", "end_time": "09:30"}, "outside_working_hours"),
            ({"start_time": "09:30", "end_time": "09:00"}, "invalid_interval"),
            ({"start_time": "09:05"}, "incorrect_duration"),
            ({"start_time": "10:00", "end_time": "11:00"}, "deadline_exceeded"),
            ({"start_time": "10:00", "end_time": "11:00"}, "event_overlap"),
            ({"start_time": "10:30", "end_time": "11:30"}, "task_overlap"),
            ({"end_time": None}, "incomplete_interval"),
            ({"start_time": None, "end_time": None}, "missing_reason"),
            ({"task_id": self.ids[1]}, "duplicate_task"),
            ({"task_id": 999}, "unknown_task"),
        ]:
            with self.subTest(code=code), self.assertRaises(PlanError) as raised:
                self.plans.prepare(self.draft({0: override}))
            self.assertIn(code, {item["code"] for item in raised.exception.errors})
        draft = self.draft()
        draft.items.pop()
        with self.assertRaises(PlanError) as raised:
            self.plans.prepare(draft)
        self.assertEqual(raised.exception.errors, [{"code": "missing_task", "task_id": self.ids[-1]}])
        self.assertEqual(self.store.read_day(None), self.initial)

    def test_stale_after_fixed_event_edit_or_task_added(self):
        first = self.plans.prepare(self.draft())
        with self.store.connect() as connection:
            connection.execute("UPDATE calendar_events SET title = 'Изменено' WHERE id = 1")
        self.assertEqual(self.plans.confirm(first["id"])["status"], "stale")
        second = self.plans.prepare(self.draft())
        self.store.add_task(self.draft().day, "Срочная задача", 60, "urgent", "13:00")
        self.assertEqual(self.plans.confirm(second["id"])["status"], "stale")
        with self.assertRaises(PlanError) as raised:
            self.plans.prepare(PlanInput(day=self.day, revision=second["revision"], items=[]))
        self.assertEqual(raised.exception.code, "stale")
        self.assertEqual(self.store.read_day(None)["placements"], [])

    def test_other_pending_proposal_becomes_stale_after_calendar_write(self):
        first = self.plans.prepare(self.draft())
        second = self.plans.prepare(self.draft())
        self.assertEqual(self.plans.confirm(first["id"])["status"], "verified")
        saved = self.store.read_day(None)
        self.assertEqual(self.plans.confirm(second["id"])["status"], "stale")
        self.assertEqual(self.store.read_day(None), saved)

    def test_move_and_release_keep_task_cards(self):
        first = self.plans.prepare(self.draft())
        self.plans.confirm(first["id"])
        release = {"start_time": None, "end_time": None, "reason": "Нужен новый интервал"}
        move = {"start_time": "15:30", "end_time": "17:00"}
        with self.assertRaises(PlanError) as raised:
            self.plans.prepare(self.draft({1: release, 2: move}))
        self.assertEqual(raised.exception.errors[0]["code"], "missing_move_reason")
        second = self.plans.prepare(self.draft({1: release, 2: {**move, "reason": "Освобождаем время"}}))
        self.assertEqual(second["changes"][1]["before"]["start_time"], "10:30")
        self.assertIsNone(second["changes"][1]["after"])
        self.assertEqual(self.plans.confirm(second["id"])["status"], "verified")
        saved = self.store.read_day(None)
        self.assertEqual(saved["tasks"], self.initial["tasks"])
        self.assertEqual(len(saved["placements"]), 3)
        self.assertEqual(saved["placements"][1]["start_time"], "15:30")

    def test_failed_write_rolls_back_the_whole_plan(self):
        proposal = self.plans.prepare(self.draft())
        with self.store.connect() as connection:
            connection.execute(f"""
                CREATE TRIGGER fail_write BEFORE INSERT ON placements WHEN NEW.task_id = {self.ids[1]}
                BEGIN SELECT RAISE(ABORT, 'test write failure'); END;
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.plans.confirm(proposal["id"])
        self.assertEqual(self.store.read_day(None), self.initial)
        self.assertEqual(self.plans.latest(self.draft().day)["status"], "pending")

    def test_verification_retry_reports_actual_differences_without_reapplying(self):
        proposal = self.plans.prepare(self.draft())
        with patch.object(self.plans, "verify", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.plans.confirm(proposal["id"])["status"], "applied")
        with self.store.connect() as connection:
            connection.execute("UPDATE placements SET start_time = '09:05' WHERE task_id = ?", (self.ids[0],))
            connection.execute("UPDATE calendar_events SET title = 'Изменено' WHERE id = 1")
        actual = self.store.read_day(None)
        result = self.plans.confirm(proposal["id"])
        self.assertEqual(result["status"], "mismatch")
        self.assertFalse(result["verification"]["fixed_events_match"])
        self.assertEqual(result["verification"]["differences"][0]["actual"]["start_time"], "09:05")
        self.assertEqual(self.store.read_day(None), actual)

    def test_interrupted_verification_finishes_on_retry_without_rewriting(self):
        proposal = self.plans.prepare(self.draft())
        with patch.object(self.plans, "verify", side_effect=sqlite3.OperationalError):
            self.assertEqual(self.plans.confirm(proposal["id"])["status"], "applied")
        saved = self.store.read_day(None)
        resumed = PlanService(PlannerStore(self.store.path))
        self.assertEqual(resumed.confirm(proposal["id"])["status"], "verified")
        self.assertEqual(self.store.read_day(None), saved)
