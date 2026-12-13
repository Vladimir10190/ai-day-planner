from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from httpx import ASGITransport, AsyncClient

from planner.config import Settings
from planner.demo import DemoClient, LONG_TITLE
from planner.web import create_app


class DemoApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db_path = Path(temporary.name) / "demo.sqlite3"

    @asynccontextmanager
    async def client(self, demo=True):
        app = create_app(Settings(), self.db_path, client=DemoClient() if demo else None, demo=demo)
        async with app.router.lifespan_context(app):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test.local") as client:
                yield client

    async def test_actual_app_runs_demo_and_preserves_calendar_until_approval(self):
        async with self.client() as client:
            original = (await client.get("/api/day")).json()
            day = original["day"]
            response = await client.post("/api/tasks", json={
                "day": day, "title": LONG_TITLE, "duration_minutes": 120, "priority": "normal", "due_time": "13:00",
            })
            response.raise_for_status()
            self.assertTrue((await client.get("/api/agent/runs", params={"day": day})).json()["demo"])
            run = await run_demo(client, day)
            self.assertEqual(run["status"], "prepared")
            errors = [error["code"] for entry in run["log"] if entry["kind"] == "tool_result"
                      for error in entry["payload"]["result"].get("errors", [])]
            self.assertIn("outside_working_hours", errors)
            changes = {change["title"]: change for change in run["proposal"]["changes"]}
            self.assertIsNone(changes[LONG_TITLE]["after"])
            self.assertIn("120 минут", changes[LONG_TITLE]["reason"])
            self.assertEqual((await client.get("/api/day")).json()["placements"], [])
            prefix = f"/api/plans/{run['proposal_id']}"
            self.assertEqual((await client.post(f"{prefix}/reject")).json()["status"], "rejected")
            self.assertEqual((await client.get("/api/day")).json()["placements"], [])
            self.assertEqual((await client.post(f"{prefix}/confirm")).json()["status"], "rejected")

            second = await run_demo(client, day)
            verified = (await client.post(f"/api/plans/{second['proposal_id']}/confirm")).json()
            self.assertEqual(verified["status"], "verified")
            self.assertEqual(verified["verification"]["differences"], [])
            self.assertTrue(verified["verification"]["fixed_events_match"])
        async with self.client() as reopened:
            current = (await reopened.get("/api/day")).json()
            self.assertEqual(len(current["tasks"]), 5)
            self.assertEqual(len(current["placements"]), 4)
            self.assertEqual(current["events"], original["events"])
            self.assertEqual(len((await reopened.get("/api/agent/runs", params={"day": day})).json()["runs"]), 2)

    async def test_stale_agent_approval_queues_one_fresh_run_and_requires_new_approval(self):
        async with self.client() as client:
            day = (await client.get("/api/day")).json()["day"]
            original = await run_demo(client, day)
            new_task = (await client.post("/api/tasks", json={
                "day": day, "title": LONG_TITLE, "duration_minutes": 120, "priority": "normal", "due_time": "13:00",
            })).json()["id"]
            prefix = f"/api/plans/{original['proposal_id']}"
            stale = (await client.post(f"{prefix}/confirm")).json()
            self.assertEqual(stale["status"], "stale")
            replan = (await client.get(f"/api/agent/runs/{stale['replan_run_id']}")).json()
            self.assertEqual(replan["status"], "prepared")
            self.assertEqual(replan["proposal"]["status"], "pending")
            self.assertIn(new_task, [row["task_id"] for row in replan["proposal"]["changes"]])
            self.assertEqual((await client.get("/api/day")).json()["placements"], [])
            repeated = (await client.post(f"{prefix}/confirm")).json()
            self.assertEqual(repeated["replan_run_id"], stale["replan_run_id"])
            self.assertEqual(len((await client.get("/api/agent/runs", params={"day": day})).json()["runs"]), 2)

    async def test_ordinary_app_without_key_reports_configuration(self):
        async with self.client(demo=False) as client:
            day = (await client.get("/api/day")).json()["day"]
            self.assertEqual((await client.get("/api/agent/runs", params={"day": day})).json(), {
                "runs": [], "ready": False, "demo": False,
            })
            self.assertEqual((await run_demo(client, day))["status"], "configuration_required")


async def run_demo(client, day):
    response = await client.post("/api/agent/runs", json={"day": day, "goal": "Подготовь план дня."})
    response.raise_for_status()
    return (await client.get(f"/api/agent/runs/{response.json()['id']}")).json()
