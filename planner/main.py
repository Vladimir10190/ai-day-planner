import asyncio
from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, NaiveDatetime, StringConstraints

from planner.agent import DayAgent
from planner.config import Settings
from planner.journal import RunJournal
from planner.llm import ChatClient
from planner.plans import ClockTime, PlanError, PlanInput, PlanService
from planner.scheduler import CheckScheduler, ScheduleError
from planner.storage import PlannerStore


PROJECT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_DIR / "planner" / "static"
settings = Settings.from_env(PROJECT_DIR / ".env")
store = PlannerStore(Path(os.getenv("PLANNER_DB_PATH", str(PROJECT_DIR / "data" / "planner.sqlite3"))), settings.app_timezone)
plans = PlanService(store)
journal = RunJournal(store)
agent = DayAgent(store, plans, journal, ChatClient(settings), settings.llm_max_steps)
scheduler = CheckScheduler(store, plans, journal, agent)


class TaskInput(BaseModel):
    day: date
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    duration_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)]
    priority: Literal["urgent", "high", "normal", "low"]
    due_time: ClockTime


class RunInput(BaseModel):
    day: date
    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class CheckInput(BaseModel):
    day: date
    starts_at: NaiveDatetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.initialize()
    journal.recover()
    stop = asyncio.Event()
    worker = asyncio.create_task(scheduler.serve(stop))
    try:
        yield
    finally:
        stop.set()
        await worker


app = FastAPI(title="План дня", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(PlanError)
async def plan_error(request: Request, error: PlanError):
    status = {"stale": 409, "invalid_plan": 422, "not_found": 404}[error.code]
    return JSONResponse(status_code=status, content={"code": error.code, "errors": error.errors})


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/day")
def read_day(day: date | None = None):
    snapshot = store.read_day(day)
    return {**snapshot, "proposal": plans.latest(date.fromisoformat(snapshot["day"]))}


@app.post("/api/tasks", status_code=201)
def add_task(task: TaskInput):
    return {"id": store.add_task(**task.model_dump())}


@app.post("/api/plans", status_code=201)
def prepare_plan(draft: PlanInput):
    return plans.prepare(draft)


@app.post("/api/plans/{plan_id}/confirm")
def confirm_plan(plan_id: int):
    return agent.save_approved_plan(plan_id)


@app.post("/api/plans/{plan_id}/reject")
def reject_plan(plan_id: int):
    return plans.reject(plan_id)


@app.get("/api/agent/runs")
def list_runs(day: date):
    return {"runs": journal.list_for_day(day), "ready": agent.client.ready}


@app.post("/api/agent/runs", status_code=202)
def start_run(run: RunInput, background_tasks: BackgroundTasks):
    run_id = journal.create(run.day, run.goal)
    background_tasks.add_task(agent.run, run_id, run.day, run.goal)
    return {"id": run_id}


@app.get("/api/agent/runs/{run_id}")
def read_run(run_id: int):
    result = journal.get(run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Запуск не найден.")
    return result


@app.get("/api/scheduled-checks")
def list_scheduled_checks(day: date):
    return scheduler.list_for_day(day)


@app.post("/api/scheduled-checks", status_code=201)
def schedule_check(check: CheckInput):
    try:
        return scheduler.schedule(check.day, check.starts_at)
    except ScheduleError as error:
        code = 409 if error.code == "no_verified_plan" else 422
        raise HTTPException(status_code=code, detail=error.code) from error
