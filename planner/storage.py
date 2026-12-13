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
"""


class PlannerStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.row_factory = sqlite3.Row
            yield connection

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            connection.execute("BEGIN IMMEDIATE")
            seeded = connection.execute(
                "SELECT 1 FROM settings WHERE name = 'demo_date'"
            ).fetchone()
            if seeded:
                return

            today = datetime.now(ZoneInfo(TIMEZONE)).date()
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
            tasks = connection.execute(
                "SELECT id, title, duration_minutes, priority, due_time FROM tasks "
                "WHERE day = ? ORDER BY due_time, id",
                (day_key,),
            ).fetchall()
            events = connection.execute(
                "SELECT id, title, start_time, end_time FROM calendar_events "
                "WHERE day = ? ORDER BY start_time, id",
                (day_key,),
            ).fetchall()
        return {
            "day": day_key,
            "timezone": TIMEZONE,
            "tasks": [dict(task) for task in tasks],
            "events": [dict(event) for event in events],
        }

    def add_task(self, day: date, title: str, duration_minutes: int, priority: str, due_time: str):
        with self.connect() as connection:
            result = connection.execute(
                "INSERT INTO tasks (day, title, duration_minutes, priority, due_time) VALUES (?, ?, ?, ?, ?)",
                (day.isoformat(), title, duration_minutes, priority, due_time),
            )
            return result.lastrowid
