from datetime import date
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from planner.agent import TOOLS, DayAgent
from planner.config import Settings
from planner.journal import RunJournal
from planner.llm import ChatClient, ModelError
from planner.plans import PlanService
from planner.storage import PlannerStore


def tool_response(*calls):
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"call-{name}", "type": "function", "function": {
            "name": name, "arguments": json.dumps(arguments, ensure_ascii=False),
        }} for name, arguments in calls
    ]}


class ScriptedClient:
    ready = True

    def __init__(self, script):
        self.script = iter(script)
        self.requests = []

    def complete(self, messages, tools):
        self.requests.append(json.loads(json.dumps(messages)))
        response = next(self.script)
        if isinstance(response, Exception):
            raise response
        return response


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = PlannerStore(Path(tmp.name) / "planner.sqlite3")
        self.store.initialize()
        self.initial = self.store.read_day(None)
        self.day = date.fromisoformat(self.initial["day"])
        self.ids = [task["id"] for task in self.initial["tasks"]]
        self.plans = PlanService(self.store)
        self.journal = RunJournal(self.store)
        self.goal = "Предложи план дня."
        self.items = [
            {"task_id": task_id, "start_time": start, "end_time": end}
            for task_id, (start, end) in zip(self.ids, [
                ("09:00", "10:00"), ("10:30", "11:30"), ("13:00", "14:30"), ("17:00", "17:30"),
            ])
        ]

    def run_agent(self, client, max_steps=10):
        run_id = self.journal.create(self.day, self.goal)
        agent = DayAgent(self.store, self.plans, self.journal, client, max_steps)
        agent.run(run_id, self.day, self.goal)
        return agent, self.journal.get(run_id)

    def test_reads_current_data_repairs_plan_and_requires_approval(self):
        urgent = self.store.add_task(self.day, "Новая задача", 120, "urgent", "13:00")
        items = [*self.items, {"task_id": urgent, "reason": "До срока нет непрерывного интервала на 120 минут"}]
        invalid = [{**items[0], "start_time": "08:30", "end_time": "09:30"}, *items[1:]]
        client = ScriptedClient([
            tool_response(("get_tasks", {}), ("get_calendar", {})),
            tool_response(("validate_plan", {"items": invalid})),
            tool_response(("validate_plan", {"items": items})),
            tool_response(("prepare_changes", {"summary": "Можно разместить четыре задачи."})),
        ])
        agent, run = self.run_agent(client)
        self.assertEqual((run["status"], run["steps"]), ("prepared", 4))
        messages = client.requests[1]
        task_result = json.loads(next(entry["content"] for entry in messages if entry.get("tool_call_id") == "call-get_tasks"))
        self.assertIn(urgent, [task["id"] for task in task_result["tasks"]])
        self.assertEqual(client.requests[2][-1]["tool_call_id"], "call-validate_plan")
        self.assertEqual(json.loads(client.requests[2][-1]["content"])["errors"][0]["code"], "outside_working_hours")
        stored_items = {item["task_id"]: item for item in run["proposal"]["items"]}
        self.assertEqual(stored_items[self.ids[0]]["start_time"], "09:00")
        self.assertEqual(stored_items[urgent]["reason"], items[-1]["reason"])
        self.assertEqual(self.store.read_day(self.day)["placements"], [])

        reloaded = RunJournal(PlannerStore(self.store.path)).get(run["id"])
        self.assertEqual(reloaded["proposal"]["status"], "pending")
        self.assertEqual(reloaded["log"], run["log"])
        self.assertEqual(agent.save_approved_plan(run["proposal_id"])["status"], "verified")
        self.assertEqual(len(self.store.read_day(self.day)["placements"]), 4)
        stored_result = self.journal.get(run["id"])["log"][-1]["payload"]
        self.assertEqual(stored_result["name"], "save_approved_plan")
        self.assertTrue(stored_result["result"]["verification"]["fixed_events_match"])

    def test_guards_tools_and_keeps_partial_result_at_limit(self):
        client = ScriptedClient([
            tool_response(("save_approved_plan", {"plan_id": 1}), ("prepare_changes", {"summary": "Готово"})),
            tool_response(("get_tasks", {}), ("get_calendar", {})),
        ])
        _, run = self.run_agent(client, max_steps=2)
        self.assertEqual((run["status"], run["steps"]), ("limit", 2))
        self.assertIsNone(run["proposal"])
        outcomes = [entry["payload"]["result"] for entry in run["log"] if entry["kind"] == "tool_result"]
        self.assertEqual([outcome["code"] for outcome in outcomes[:2]], ["approval_required", "read_tasks_and_calendar_first"])
        self.assertEqual(outcomes[2]["tasks"], self.initial["tasks"])
        self.assertNotIn("save_approved_plan", [tool["function"]["name"] for tool in TOOLS])

    def test_retries_transient_error_once_and_counts_both_attempts(self):
        client = ScriptedClient([ModelError("тайм-аут", retryable=True), ModelError("сбой", retryable=True)])
        _, run = self.run_agent(client)
        self.assertEqual((run["status"], run["steps"]), ("failed", 2))
        self.assertEqual(len(client.requests), 2)
        self.assertEqual([entry["kind"] for entry in run["log"]], ["model_call", "model_error"] * 2)

    def test_text_response_cannot_be_used_as_a_plan(self):
        _, run = self.run_agent(ScriptedClient([{"role": "assistant", "content": "Всё готово."}]))
        self.assertEqual(run["status"], "incomplete")
        self.assertIsNone(run["proposal"])
        self.assertEqual(run["log"][-1]["payload"]["text"], "Всё готово.")

    def test_storage_error_is_logged_without_success(self):
        client = ScriptedClient([tool_response(("get_tasks", {}))])
        with patch.object(self.store, "read_day", side_effect=sqlite3.OperationalError):
            _, run = self.run_agent(client)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["log"][-1]["payload"]["result"]["code"], "storage_error")

    def test_without_key_records_configuration_required_and_makes_no_request(self):
        def unexpected_request(request):
            self.fail("A run without a key must not send requests")

        client = ChatClient(Settings(), transport=httpx.MockTransport(unexpected_request))
        _, run = self.run_agent(client)
        self.assertEqual((run["status"], run["steps"]), ("configuration_required", 0))

    def test_agent_rereads_changed_source_before_preparing(self):
        client = ScriptedClient([
            tool_response(("get_tasks", {}), ("get_calendar", {})),
            tool_response(("validate_plan", {"items": self.items})),
            tool_response(("prepare_changes", {"summary": "Первый вариант"})),
            tool_response(("get_tasks", {}), ("get_calendar", {})),
        ])
        complete = client.complete

        def change_data_after_validation(messages, tools):
            if len(client.requests) == 2:
                self.store.add_task(self.day, "Новая задача", 30, "high", "13:00")
            return complete(messages, tools)

        with patch.object(client, "complete", side_effect=change_data_after_validation):
            _, run = self.run_agent(client, max_steps=4)
        self.assertEqual(run["status"], "limit")
        outcomes = [entry["payload"]["result"] for entry in run["log"] if entry["kind"] == "tool_result"]
        self.assertEqual(outcomes[3]["code"], "stale")
        self.assertEqual(len(outcomes[4]["tasks"]), len(self.ids) + 1)
        self.assertIsNone(run["proposal"])


class ClientTests(unittest.TestCase):
    def test_loads_dotenv_and_formats_openai_request(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"LLM_MAX_STEPS": "7"}, clear=True):
            env = Path(tmp) / ".env"
            env.write_text("LLM_API_KEY=fake-transport-token\nLLM_MAX_STEPS=4\nLLM_TIMEOUT_SECONDS=12\n", encoding="utf-8")
            settings = Settings.from_env(env)
        self.assertEqual(settings.llm_max_steps, 7)
        self.assertEqual(settings.llm_timeout_seconds, 12)

        def reply(request):
            self.assertEqual(str(request.url), "https://api.vsellm.ru/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer fake-transport-token")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "qwen/qwen3.7-flash")
            self.assertEqual(payload["tools"], TOOLS)
            return httpx.Response(200, json={"choices": [{"message": tool_response(("get_calendar", {}))}]})

        client = ChatClient(settings, transport=httpx.MockTransport(reply))
        self.assertEqual(client.complete([{"role": "user", "content": "План"}], TOOLS), tool_response(("get_calendar", {})))

    def test_auth_error_is_safe_and_not_retried(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(401, text="provider details"))
        client = ChatClient(Settings(llm_api_key="mock"), transport=transport)
        with self.assertRaises(ModelError) as raised:
            client.complete([], TOOLS)
        self.assertFalse(raised.exception.retryable)
        self.assertNotIn("provider details", str(raised.exception))
