import os
from pathlib import Path

from planner.config import Settings
from planner.web import PROJECT_DIR, create_app


settings = Settings.from_env(PROJECT_DIR / ".env")
db_path = Path(os.getenv("PLANNER_DB_PATH", str(PROJECT_DIR / "data" / "planner.sqlite3")))
app = create_app(settings, db_path)
