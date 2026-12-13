import argparse
import json
from pathlib import Path
from tempfile import mkdtemp

import uvicorn

from planner.config import Settings
from planner.llm import ModelError
from planner.storage import DEMO_TASKS
from planner.web import PROJECT_DIR, create_app


URGENT_TITLE = "Проверить срочную заявку"
LONG_TITLE = "Задача на 120 минут"
INITIAL = dict(zip((task[0] for task in DEMO_TASKS), (
    ("09:00", "10:00"), ("10:30", "11:30"), ("13:00", "14:30"), ("17:00", "17:30"),
)))
WITH_URGENT = {
    **INITIAL,
    DEMO_TASKS[1][0]: ("13:00", "14:00"),
    DEMO_TASKS[2][0]: ("15:30", "17:00"),
    URGENT_TITLE: ("10:30", "11:30"),
}


class DemoClient:
    ready = True

    @staticmethod
    def response(messages, *calls):
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": f"demo-{len(messages)}-{index}", "type": "function", "function": {
                "name": name, "arguments": json.dumps(arguments, ensure_ascii=False),
            }} for index, (name, arguments) in enumerate(calls)
        ]}

    def complete(self, messages, tools):
        call_names = {
            call["id"]: call["function"]["name"]
            for message in messages for call in message.get("tool_calls", [])
        }
        results = {
            call_names[message["tool_call_id"]]: json.loads(message["content"])
            for message in messages if message["role"] == "tool"
        }
        last_tool = call_names.get(messages[-1].get("tool_call_id"))
        if last_tool is None or results[last_tool].get("code") == "stale":
            return self.response(messages, ("get_tasks", {}), ("get_calendar", {}))

        tasks = results["get_tasks"]["tasks"]
        calendar = results["get_calendar"]
        review = calendar.get("review")
        if review and review["current"]:
            return self.response(messages, ("report_current_plan", {}))

        items, summary = demo_candidate(tasks, calendar["placements"])
        if last_tool == "get_calendar" and review is None and not calendar["placements"]:
            # The first candidate is intentionally malformed to demonstrate a repair.
            for item in items:
                if (item.get("start_time"), item.get("end_time")) == ("09:00", "10:00"):
                    item.update(start_time="08:30", end_time="09:30")
                    break
            return self.response(messages, ("validate_plan", {"items": items}))
        if last_tool == "validate_plan":
            if results[last_tool]["ok"]:
                return self.response(messages, ("prepare_changes", {"items": items, "summary": summary}))
            validations = sum(name == "validate_plan" for name in call_names.values())
            if validations > 1:
                raise ModelError("Учебные интервалы конфликтуют с текущими данными. Запустите демонстрацию с чистой базой.")
        return self.response(messages, ("validate_plan", {"items": items}))


def demo_candidate(tasks, placements):
    urgent = any(task["title"] == URGENT_TITLE for task in tasks)
    previous = {row["task_id"]: (row["start_time"], row["end_time"]) for row in placements}
    template = WITH_URGENT if urgent else INITIAL
    items = []
    used = set()
    for task in tasks:
        task_id, title = task["id"], task["title"]
        slot = template.get(title)
        if slot and slot not in used:
            used.add(slot)
            reason = ""
            if task_id in previous and previous[task_id] != slot:
                reason = "Освобождаем время для срочной заявки и соблюдаем сроки."
            items.append({"task_id": task_id, "start_time": slot[0], "end_time": slot[1], "reason": reason})
        else:
            reason = "У учебного сценария нет интервала для этой задачи."
            if title == LONG_TITLE:
                reason = "До 13:00 окна между фиксированными событиями длятся максимум 60 минут. Нужны 120 минут подряд."
            items.append({"task_id": task_id, "reason": reason})

    if urgent:
        summary = "Срочная заявка занимает 10:30–11:30. Черновик отчёта и обратная связь перемещены с учётом сроков."
    else:
        summary = "Учебные задачи размещены с учётом встреч, длительности и сроков."
    if any("start_time" not in item for item in items):
        summary += " Для задач без интервала проверьте причины и решите, нужен ли дополнительный интервал или другая дата."
    return items, summary


def main():
    parser = argparse.ArgumentParser(description="Локальная демонстрация планировщика без API-ключа.")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--db", type=Path, help="Путь к ранее созданной демонстрационной SQLite-базе.")
    args = parser.parse_args()
    db_path = args.db
    if db_path is None:
        root = PROJECT_DIR / "data"
        root.mkdir(parents=True, exist_ok=True)
        db_path = Path(mkdtemp(prefix="demo-", dir=root)) / "planner.sqlite3"
    print(f"Демонстрация: http://127.0.0.1:{args.port}/", flush=True)
    print(f"Демонстрационная база: {db_path.resolve()}", flush=True)
    uvicorn.run(create_app(Settings(), db_path, client=DemoClient(), demo=True), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
