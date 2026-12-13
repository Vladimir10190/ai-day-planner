import json

from planner.plans import PlanService


class RunJournal:
    def __init__(self, store):
        self.store = store

    def create(self, day, goal):
        with self.store.connect() as connection:
            return self.insert_run(connection, day.isoformat(), goal)

    @staticmethod
    def insert_run(connection, day, goal):
        row = connection.execute("INSERT INTO agent_runs (day, goal) VALUES (?, ?)", (day, goal))
        return row.lastrowid

    def claim(self, run_id):
        with self.store.connect() as connection:
            changed = connection.execute(
                "UPDATE agent_runs SET status = 'running', started_at = CURRENT_TIMESTAMP "
                "WHERE id = ? AND status = 'queued'", (run_id,)
            )
            return changed.rowcount == 1

    def finish(self, run_id, status, message):
        with self.store.connect() as connection:
            connection.execute(
                "UPDATE agent_runs SET status = ?, message = ?, finished_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, message, run_id),
            )

    def recover(self):
        with self.store.connect() as connection:
            connection.execute("""
                UPDATE agent_runs SET status = 'prepared', message = 'Предложение сохранено и ждёт решения.',
                finished_at = CURRENT_TIMESTAMP WHERE status = 'running' AND proposal_id IS NOT NULL
            """)
            connection.execute("""
                UPDATE agent_runs SET status = 'interrupted', message = 'Выполнение прервано перезапуском сервера.',
                finished_at = CURRENT_TIMESTAMP WHERE status IN ('queued', 'running')
            """)

    def record(self, run_id, step, kind, payload):
        with self.store.connect() as connection:
            if kind == "model_call":
                connection.execute("UPDATE agent_runs SET steps = ? WHERE id = ?", (step, run_id))
            connection.execute(
                "INSERT INTO agent_log (run_id, step, kind, payload) VALUES (?, ?, ?, ?)",
                (run_id, step, kind, json.dumps(payload, ensure_ascii=False)),
            )

    def list_for_day(self, day):
        with self.store.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT a.*, s.id AS scheduled_check_id FROM agent_runs a "
                "LEFT JOIN scheduled_checks s ON s.run_id = a.id WHERE a.day = ? ORDER BY a.id DESC", (day.isoformat(),)
            )]

    def get(self, run_id):
        with self.store.connect() as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT a.*, s.id AS scheduled_check_id FROM agent_runs a LEFT JOIN scheduled_checks s ON s.run_id = a.id "
                "WHERE a.id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["log"] = [
                {**dict(entry), "payload": json.loads(entry["payload"])}
                for entry in connection.execute("SELECT * FROM agent_log WHERE run_id = ? ORDER BY id", (run_id,))
            ]
            result["proposal"] = PlanService.get(connection, row["proposal_id"]) if row["proposal_id"] else None
            return result

    def for_proposal(self, plan_id):
        with self.store.connect() as connection:
            return connection.execute("SELECT id, steps FROM agent_runs WHERE proposal_id = ?", (plan_id,)).fetchone()

    def queue_replan(self, plan_id):
        with self.store.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            queued = connection.execute("SELECT run_id FROM stale_replans WHERE proposal_id = ?", (plan_id,)).fetchone()
            if queued:
                return queued["run_id"], None
            original = connection.execute("SELECT day, goal FROM agent_runs WHERE proposal_id = ?", (plan_id,)).fetchone()
            if original is None:
                return None, None
            # Reuse the original goal. The agent obtains a fresh snapshot for every new run.
            run_id = self.insert_run(connection, original["day"], original["goal"])
            connection.execute("INSERT INTO stale_replans (proposal_id, run_id) VALUES (?, ?)", (plan_id, run_id))
            return run_id, dict(original)
