from contextlib import asynccontextmanager
from datetime import date
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from planner.storage import PlannerStore


PROJECT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_DIR / "planner" / "static"
store = PlannerStore(Path(os.getenv("PLANNER_DB_PATH", str(PROJECT_DIR / "data" / "planner.sqlite3"))))


class TaskInput(BaseModel):
    day: date
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    duration_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)]
    priority: Literal["urgent", "high", "normal", "low"]
    due_time: Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.initialize()
    yield


app = FastAPI(title="План дня", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/day")
def read_day(day: date | None = None):
    return store.read_day(day)


@app.post("/api/tasks", status_code=201)
def add_task(task: TaskInput):
    return {"id": store.add_task(**task.model_dump())}
