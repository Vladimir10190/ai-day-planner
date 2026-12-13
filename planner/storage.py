from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo


TIMEZONE = "Europe/Moscow"
DEMO_DATE = date(2026, 12, 22)

DEMO_TASKS = (
    ("Отправить материалы к встрече", 60, "high", "10:00"),
    ("Подготовить черновик отчёта", 60, "high", "15:00"),
    ("Разобрать обратную связь", 90, "normal", "17:30"),
    ("Обновить список вопросов", 30, "low", "18:00"),
)
DEMO_EVENTS = (
    ("Командная встреча", "10:00", "10:30"),
    ("Внешний созвон", "11:30", "13:00"),
    ("Встреча по проекту", "15:00", "15:30"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 160),
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes BETWEEN 1 AND 1440),
    priority TEXT NOT NULL CHECK (priority IN ('urgent', 'high', 'normal', 'low')),
    due_time TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    title TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL CHECK (end_time > start_time)
);
CREATE INDEX IF NOT EXISTS tasks_day ON tasks(day);
CREATE INDEX IF NOT EXISTS calendar_events_day ON calendar_events(day);
CREATE UNIQUE INDEX IF NOT EXISTS task_id_day ON tasks(id, day);
CREATE TABLE IF NOT EXISTS placements (
    task_id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL CHECK (end_time > start_time),
    FOREIGN KEY (task_id, day) REFERENCES tasks(id, day) ON DELETE CASCADE ON UPDATE CASCADE
);
CREATE TABLE IF NOT EXISTS day_revisions (
    day TEXT PRIMARY KEY,
    revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    revision INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'rejected', 'stale', 'applied', 'verified', 'mismatch')),
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS proposals_day ON proposals(day, id);
CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    steps INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT,
    proposal_id INTEGER UNIQUE REFERENCES proposals(id)
);
CREATE INDEX IF NOT EXISTS agent_runs_day ON agent_runs(day, id);
CREATE TABLE IF NOT EXISTS stale_replans (
    proposal_id INTEGER PRIMARY KEY REFERENCES proposals(id),
    run_id INTEGER NOT NULL UNIQUE REFERENCES agent_runs(id)
);
CREATE TABLE IF NOT EXISTS agent_log (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES agent_runs(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    step INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_log_run ON agent_log(run_id, id);
CREATE TABLE IF NOT EXISTS scheduled_checks (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    run_id INTEGER UNIQUE REFERENCES agent_runs(id),
    UNIQUE(day, starts_at)
);
CREATE INDEX IF NOT EXISTS scheduled_checks_due ON scheduled_checks(starts_at) WHERE run_id IS NULL;
"""


def revision_triggers():
    triggers = []
    for table in ("tasks", "calendar_events", "placements"):
        for operation, rows in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
            statements = []
            for row in rows:
                statements.append(f"""
                    INSERT INTO day_revisions (day, revision) VALUES ({row}.day, 1)
                    ON CONFLICT(day) DO UPDATE SET revision = revision + 1;
                """)
            triggers.append(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_revision_{operation.lower()}
                AFTER {operation} ON {table} BEGIN {''.join(statements)} END;
            """)
    return "\n".join(triggers)


class PlannerStore:
    def __init__(self, path: Path, timezone: str = TIMEZONE):
        self.path = path
        self.timezone = timezone

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as connection, connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA + revision_triggers())
            connection.execute("BEGIN IMMEDIATE")
            seeded = connection.execute(
                "SELECT 1 FROM settings WHERE name = 'demo_date'"
            ).fetchone()
            if seeded:
                return

            today = datetime.now(ZoneInfo(self.timezone)).date()
            demo_day = max(DEMO_DATE, today + timedelta(days=1)).isoformat()
            connection.executemany(
                "INSERT INTO tasks (day, title, duration_minutes, priority, due_time) VALUES (?, ?, ?, ?, ?)",
                [(demo_day, *task) for task in DEMO_TASKS],
            )
            connection.executemany(
                "INSERT INTO calendar_events (day, title, start_time, end_time) VALUES (?, ?, ?, ?)",
                [(demo_day, *event) for event in DEMO_EVENTS],
            )
            connection.execute("INSERT INTO settings VALUES ('demo_date', ?)", (demo_day,))

    def read_day(self, day: date | None):
        with self.connect() as connection:
            connection.execute("BEGIN")
            day_key = day.isoformat() if day else connection.execute(
                "SELECT value FROM settings WHERE name = 'demo_date'"
            ).fetchone()["value"]
            return self.snapshot(connection, day_key)

    def snapshot(self, connection, day: str):
        revision = connection.execute("SELECT revision FROM day_revisions WHERE day = ?", (day,)).fetchone()
        tasks = connection.execute(
            "SELECT id, title, duration_minutes, priority, due_time FROM tasks WHERE day = ? ORDER BY due_time, id",
            (day,),
        )
        events = connection.execute(
            "SELECT id, title, start_time, end_time FROM calendar_events WHERE day = ? ORDER BY start_time, id",
            (day,),
        )
        placements = connection.execute(
            "SELECT task_id, start_time, end_time FROM placements WHERE day = ? ORDER BY task_id", (day,),
        )
        return {
            "day": day,
            "timezone": self.timezone,
            "revision": revision["revision"] if revision else 0,
            "tasks": [dict(row) for row in tasks],
            "events": [dict(row) for row in events],
            "placements": [dict(row) for row in placements],
        }

    def add_task(self, day: date, title: str, duration_minutes: int, priority: str, due_time: str):
        with self.connect() as connection:
            result = connection.execute(
                "INSERT INTO tasks (day, title, duration_minutes, priority, due_time) VALUES (?, ?, ?, ?, ?)",
                (day.isoformat(), title, duration_minutes, priority, due_time),
            )
            return result.lastrowid
