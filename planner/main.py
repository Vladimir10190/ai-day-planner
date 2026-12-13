from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from planner.plans import ClockTime, PlanError, PlanInput, PlanService
from planner.storage import PlannerStore


PROJECT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_DIR / "planner" / "static"
store = PlannerStore(Path(os.getenv("PLANNER_DB_PATH", str(PROJECT_DIR / "data" / "planner.sqlite3"))))
plans = PlanService(store)


class TaskInput(BaseModel):
    day: date
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    duration_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)]
    priority: Literal["urgent", "high", "normal", "low"]
    due_time: ClockTime


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.initialize()
    yield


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
    return plans.confirm(plan_id)


@app.post("/api/plans/{plan_id}/reject")
def reject_plan(plan_id: int):
    return plans.reject(plan_id)
