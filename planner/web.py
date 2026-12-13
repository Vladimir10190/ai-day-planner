import asyncio
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request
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
router = APIRouter()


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
    app.state.store.initialize()
    app.state.journal.recover()
    stop = asyncio.Event()
    worker = asyncio.create_task(app.state.scheduler.serve(stop))
    try:
        yield
    finally:
        stop.set()
        await worker


async def plan_error(request: Request, error: PlanError):
    status = {"stale": 409, "invalid_plan": 422, "not_found": 404}[error.code]
    return JSONResponse(status_code=status, content={"code": error.code, "errors": error.errors})


@router.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/api/day")
def read_day(request: Request, day: date | None = None):
    snapshot = request.app.state.store.read_day(day)
    return {**snapshot, "proposal": request.app.state.plans.latest(date.fromisoformat(snapshot["day"]))}


@router.post("/api/tasks", status_code=201)
def add_task(task: TaskInput, request: Request):
    return {"id": request.app.state.store.add_task(**task.model_dump())}


@router.post("/api/plans", status_code=201)
def prepare_plan(draft: PlanInput, request: Request):
    return request.app.state.plans.prepare(draft)


@router.post("/api/plans/{plan_id}/confirm")
def confirm_plan(plan_id: int, request: Request, background_tasks: BackgroundTasks):
    state = request.app.state
    plan = state.agent.save_approved_plan(plan_id)
    if plan["status"] == "stale":
        run_id, new_run = state.journal.queue_replan(plan_id)
        if run_id is not None:
            plan["replan_run_id"] = run_id
        if new_run:
            background_tasks.add_task(state.agent.run, run_id, date.fromisoformat(new_run["day"]), new_run["goal"])
    return plan


@router.post("/api/plans/{plan_id}/reject")
def reject_plan(plan_id: int, request: Request):
    return request.app.state.plans.reject(plan_id)


@router.get("/api/agent/runs")
def list_runs(day: date, request: Request):
    state = request.app.state
    return {"runs": state.journal.list_for_day(day), "ready": state.agent.client.ready, "demo": state.demo}


@router.post("/api/agent/runs", status_code=202)
def start_run(run: RunInput, background_tasks: BackgroundTasks, request: Request):
    state = request.app.state
    run_id = state.journal.create(run.day, run.goal)
    background_tasks.add_task(state.agent.run, run_id, run.day, run.goal)
    return {"id": run_id}


@router.get("/api/agent/runs/{run_id}")
def read_run(run_id: int, request: Request):
    result = request.app.state.journal.get(run_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Запуск не найден.")
    return result


@router.get("/api/scheduled-checks")
def list_scheduled_checks(day: date, request: Request):
    return request.app.state.scheduler.list_for_day(day)


@router.post("/api/scheduled-checks", status_code=201)
def schedule_check(check: CheckInput, request: Request):
    try:
        return request.app.state.scheduler.schedule(check.day, check.starts_at)
    except ScheduleError as error:
        code = 409 if error.code == "no_verified_plan" else 422
        raise HTTPException(status_code=code, detail=error.code) from error


def create_app(settings: Settings, db_path: Path, client=None, demo: bool = False):
    application = FastAPI(title="План дня", lifespan=lifespan)
    store = PlannerStore(db_path, settings.app_timezone)
    plans = PlanService(store)
    journal = RunJournal(store)
    agent = DayAgent(store, plans, journal, ChatClient(settings) if client is None else client, settings.llm_max_steps)
    application.state.store = store
    application.state.plans = plans
    application.state.journal = journal
    application.state.agent = agent
    application.state.scheduler = CheckScheduler(store, plans, journal, agent)
    application.state.demo = demo
    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    application.include_router(router)
    application.add_exception_handler(PlanError, plan_error)
    return application
