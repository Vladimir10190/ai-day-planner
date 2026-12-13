from datetime import date
from itertools import combinations
import json
import sqlite3
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from planner.storage import PlannerStore


ClockTime = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class PlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: Annotated[int, Field(strict=True, gt=0)]
    start_time: ClockTime | None = None
    end_time: ClockTime | None = None
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""


class PlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: date
    revision: Annotated[int, Field(strict=True, ge=0)]
    items: list[PlanItem]


class PlanError(Exception):
    def __init__(self, code, errors=()):
        super().__init__(code)
        self.code = code
        self.errors = list(errors)


def minutes(clock: str) -> int:
    hours, remainder = map(int, clock.split(":"))
    return hours * 60 + remainder


def interval(item):
    return {"start_time": item.start_time, "end_time": item.end_time} if item.start_time else None


def placements_by_task(placements):
    return {
        row["task_id"]: {"start_time": row["start_time"], "end_time": row["end_time"]}
        for row in placements
    }


def validate_plan(snapshot, items: list[PlanItem]):
    tasks = {task["id"]: task for task in snapshot["tasks"]}
    previous = placements_by_task(snapshot["placements"])
    seen = set()
    errors = []
    scheduled = []

    for item in items:
        task_id = item.task_id
        if task_id in seen:
            errors.append({"code": "duplicate_task", "task_id": task_id})
            continue
        seen.add(task_id)
        if task_id not in tasks:
            errors.append({"code": "unknown_task", "task_id": task_id})
            continue
        if item.start_time is None or item.end_time is None:
            if item.start_time or item.end_time:
                errors.append({"code": "incomplete_interval", "task_id": task_id})
            elif not item.reason:
                errors.append({"code": "missing_reason", "task_id": task_id})
            continue

        start, end = minutes(item.start_time), minutes(item.end_time)
        if end <= start:
            errors.append({"code": "invalid_interval", "task_id": task_id})
            continue
        task = tasks[task_id]
        if start < 9 * 60 or end > 18 * 60:
            errors.append({"code": "outside_working_hours", "task_id": task_id})
        if end - start != task["duration_minutes"]:
            errors.append({"code": "incorrect_duration", "task_id": task_id})
        if item.end_time > task["due_time"]:
            errors.append({"code": "deadline_exceeded", "task_id": task_id})
        if task_id in previous and previous[task_id] != interval(item) and not item.reason:
            errors.append({"code": "missing_move_reason", "task_id": task_id})
        scheduled.append(item)

        for event in snapshot["events"]:
            if item.start_time < event["end_time"] and event["start_time"] < item.end_time:
                errors.append({"code": "event_overlap", "task_id": task_id, "event_id": event["id"]})

    for first, second in combinations(scheduled, 2):
        if first.start_time < second.end_time and second.start_time < first.end_time:
            errors.append({"code": "task_overlap", "task_id": first.task_id, "other_task_id": second.task_id})

    errors.extend({"code": "missing_task", "task_id": task_id} for task_id in sorted(tasks.keys() - seen))
    return errors


def plan_changes(snapshot, items):
    previous = placements_by_task(snapshot["placements"])
    by_task = {item.task_id: item for item in items}
    return [
        {
            "task_id": task["id"],
            "title": task["title"],
            "before": previous.get(task["id"]),
            "after": interval(by_task[task["id"]]),
            "reason": by_task[task["id"]].reason,
        }
        for task in snapshot["tasks"]
    ]


def plan_record(row):
    return {
        "id": row["id"],
        "day": row["day"],
        "revision": row["revision"],
        "status": row["status"],
        **json.loads(row["payload"]),
    }


def placement_differences(expected, actual):
    return [
        {"task_id": task_id, "expected": expected.get(task_id), "actual": actual.get(task_id)}
        for task_id in sorted(expected.keys() | actual.keys())
        if expected.get(task_id) != actual.get(task_id)
    ]


def expected_placements(plan):
    return {change["task_id"]: change["after"] for change in plan["changes"] if change["after"]}


def planning_tasks(tasks):
    return {task["id"]: (task["duration_minutes"], task["priority"], task["due_time"]) for task in tasks}


def fixed_intervals(events):
    return [(event["id"], event["start_time"], event["end_time"]) for event in events]


def review_confirmed(snapshot, plan):
    if not plan:
        return {"current": False, "code": "no_verified_plan"}
    current_tasks = planning_tasks(snapshot["tasks"])
    original_ids = {item["task_id"] for item in plan["items"]}
    baseline_tasks = plan.get("source_tasks")
    changed_tasks = []
    legacy_revision_matches = True
    if baseline_tasks is None:
        # Stage 3 counted a placement update twice (OLD and NEW) and insert/delete once.
        writes = sum(
            2 if change["before"] and change["after"] else 1
            for change in plan["changes"] if change["before"] != change["after"]
        )
        legacy_revision_matches = snapshot["revision"] == plan["revision"] + writes
    else:
        previous_tasks = planning_tasks(baseline_tasks)
        changed_tasks = sorted(task_id for task_id in original_ids & current_tasks.keys()
                               if previous_tasks[task_id] != current_tasks[task_id])

    added = sorted(current_tasks.keys() - original_ids)
    removed = sorted(original_ids - current_tasks.keys())
    placements = placement_differences(expected_placements(plan), placements_by_task(snapshot["placements"]))
    events_changed = fixed_intervals(plan["fixed_events"]) != fixed_intervals(snapshot["events"])
    return {
        "current": legacy_revision_matches and not any((added, removed, changed_tasks, placements, events_changed)),
        "last_verified_plan": {
            "id": plan["id"], "tasks": baseline_tasks, "items": plan["items"], "fixed_events": plan["fixed_events"],
        },
        "added_task_ids": added,
        "removed_task_ids": removed,
        "changed_task_ids": changed_tasks,
        "placement_differences": placements,
        "fixed_times_changed": events_changed,
        "legacy_revision_matches": legacy_revision_matches,
    }


class PlanService:
    def __init__(self, store: PlannerStore):
        self.store = store

    def latest(self, day: date):
        with self.store.connect() as connection:
            row = connection.execute(
                "SELECT * FROM proposals WHERE day = ? ORDER BY id DESC LIMIT 1", (day.isoformat(),)
            ).fetchone()
            return plan_record(row) if row else None

    @staticmethod
    def latest_verified(connection, day: str):
        row = connection.execute(
            "SELECT * FROM proposals WHERE day = ? AND status = 'verified' ORDER BY id DESC LIMIT 1", (day,)
        ).fetchone()
        return plan_record(row) if row else None

    def review_day(self, day: date):
        with self.store.connect() as connection:
            connection.execute("BEGIN")
            snapshot = self.store.snapshot(connection, day.isoformat())
            return snapshot, review_confirmed(snapshot, self.latest_verified(connection, snapshot["day"]))

    def prepare(self, draft: PlanInput, run_id: int | None = None):
        day = draft.day.isoformat()
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            snapshot = self.store.snapshot(connection, day)
            if snapshot["revision"] != draft.revision:
                raise PlanError("stale")
            errors = validate_plan(snapshot, draft.items)
            if errors:
                raise PlanError("invalid_plan", errors)
            payload = {
                "items": [item.model_dump() for item in draft.items],
                "changes": plan_changes(snapshot, draft.items),
                "fixed_events": snapshot["events"],
                "source_tasks": snapshot["tasks"],
                "verification": None,
            }
            result = connection.execute(
                "INSERT INTO proposals (day, revision, status, payload) VALUES (?, ?, 'pending', ?)",
                (day, draft.revision, json.dumps(payload, ensure_ascii=False)),
            )
            if run_id is not None:
                connection.execute("UPDATE agent_runs SET proposal_id = ? WHERE id = ?", (result.lastrowid, run_id))
            return self.get(connection, result.lastrowid)

    def reject(self, plan_id: int):
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            plan = self.get(connection, plan_id)
            if plan["status"] == "pending":
                connection.execute("UPDATE proposals SET status = 'rejected' WHERE id = ?", (plan_id,))
                plan["status"] = "rejected"
            return plan

    def confirm(self, plan_id: int):
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            plan = self.get(connection, plan_id)
            if plan["status"] == "pending":
                self.apply(connection, plan)

        if plan["status"] in ("applied", "mismatch"):
            try:
                return self.verify(plan_id)
            except sqlite3.Error:
                return plan
        return plan

    def apply(self, connection, plan):
        day = plan["day"]
        snapshot = self.store.snapshot(connection, day)
        if snapshot["revision"] != plan["revision"]:
            status = "stale"
        else:
            items = [PlanItem.model_validate(item) for item in plan["items"]]
            errors = validate_plan(snapshot, items)
            if errors:
                raise PlanError("invalid_plan", errors)
            for change in plan_changes(snapshot, items):
                before, after = change["before"], change["after"]
                if before == after:
                    continue
                task_id = change["task_id"]
                if after is None:
                    connection.execute("DELETE FROM placements WHERE task_id = ? AND day = ?", (task_id, day))
                else:
                    connection.execute(
                        "INSERT INTO placements (task_id, day, start_time, end_time) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(task_id) DO UPDATE SET start_time = excluded.start_time, end_time = excluded.end_time",
                        (task_id, day, after["start_time"], after["end_time"]),
                    )
            status = "applied"
        connection.execute("UPDATE proposals SET status = ? WHERE id = ?", (status, plan["id"]))
        plan["status"] = status

    def verify(self, plan_id: int):
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            plan = self.get(connection, plan_id)
            if plan["status"] not in ("applied", "mismatch"):
                return plan
            actual = self.store.snapshot(connection, plan["day"])
            actual_intervals = placements_by_task(actual["placements"])
            differences = placement_differences(expected_placements(plan), actual_intervals)
            fixed_match = plan["fixed_events"] == actual["events"]
            status = "verified" if not differences and fixed_match else "mismatch"
            payload = {
                "items": plan["items"],
                "changes": plan["changes"],
                "fixed_events": plan["fixed_events"],
                "source_tasks": plan.get("source_tasks"),
                "verification": {"fixed_events_match": fixed_match, "differences": differences},
            }
            connection.execute(
                "UPDATE proposals SET status = ?, payload = ? WHERE id = ?",
                (status, json.dumps(payload, ensure_ascii=False), plan_id),
            )
            return self.get(connection, plan_id)

    @staticmethod
    def get(connection, plan_id: int):
        row = connection.execute("SELECT * FROM proposals WHERE id = ?", (plan_id,)).fetchone()
        if row is None:
            raise PlanError("not_found")
        return plan_record(row)
