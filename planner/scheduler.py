import asyncio
from datetime import date, datetime, timezone
import logging
import sqlite3
from zoneinfo import ZoneInfo


UTC = timezone.utc
LOGGER = logging.getLogger(__name__)
GOAL = (
    "Проверь актуальные задачи и календарь на выбранную дату. Определи, появились ли новые задачи или изменения, "
    "из-за которых нужно пересмотреть сохранённый план. Если изменения нужны, предложи обновлённое расписание "
    "и объясни причины. Фиксированные события сохраняй. Изменения календаря подготовь для подтверждения пользователем."
)


class ScheduleError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def utc_instant(local_time, timezone_name):
    zone = ZoneInfo(timezone_name)
    candidates = set()
    for fold in (0, 1):
        moment = local_time.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if moment.astimezone(zone).replace(tzinfo=None) == local_time:
            candidates.add(moment)
    if len(candidates) != 1:
        raise ScheduleError("ambiguous_time")
    return candidates.pop()


class CheckScheduler:
    def __init__(self, store, plans, journal, agent):
        self.store = store
        self.plans = plans
        self.journal = journal
        self.agent = agent

    def schedule(self, day: date, local_time: datetime):
        starts_at = utc_instant(local_time, self.store.timezone)
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if starts_at <= datetime.now(UTC):
                raise ScheduleError("past_time")
            day_key = day.isoformat()
            if not self.plans.latest_verified(connection, day_key):
                raise ScheduleError("no_verified_plan")
            start_key = starts_at.isoformat(timespec="microseconds")
            connection.execute(
                "INSERT INTO scheduled_checks (day, starts_at) VALUES (?, ?) ON CONFLICT(day, starts_at) DO NOTHING",
                (day_key, start_key),
            )
            return dict(connection.execute(
                "SELECT * FROM scheduled_checks WHERE day = ? AND starts_at = ?", (day_key, start_key)
            ).fetchone())

    def list_for_day(self, day: date):
        with self.store.connect() as connection:
            can_schedule = self.plans.latest_verified(connection, day.isoformat()) is not None
            rows = connection.execute(
                "SELECT s.*, COALESCE(a.status, 'waiting') AS status, a.started_at, a.message "
                "FROM scheduled_checks s LEFT JOIN agent_runs a ON a.id = s.run_id "
                "WHERE s.day = ? ORDER BY s.starts_at DESC", (day.isoformat(),)
            )
            return {"can_schedule": can_schedule, "checks": [dict(row) for row in rows]}

    def claim_due(self, now: datetime):
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM scheduled_checks WHERE run_id IS NULL AND starts_at <= ? ORDER BY starts_at, id LIMIT 1",
                (now.astimezone(UTC).isoformat(timespec="microseconds"),),
            ).fetchone()
            if row is None:
                return None
            run_id = self.journal.insert_run(connection, row["day"], GOAL)
            connection.execute("UPDATE scheduled_checks SET run_id = ? WHERE id = ?", (run_id, row["id"]))
            return run_id, date.fromisoformat(row["day"])

    def run_due(self):
        job = self.claim_due(datetime.now(UTC))
        if job is not None:
            run_id, day = job
            try:
                self.agent.run(run_id, day, GOAL, scheduled=True)
            except Exception:
                LOGGER.exception("Scheduled check %s failed", run_id)
                self.journal.finish(run_id, "failed", "Не удалось завершить проверку по расписанию.")

    async def serve(self, stop: asyncio.Event):
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.run_due)
            except sqlite3.Error:
                LOGGER.exception("Scheduled check storage error")
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except asyncio.TimeoutError:
                continue
