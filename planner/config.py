import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr


class Settings(BaseModel):
    model_config = ConfigDict(validate_default=True)

    llm_base_url: HttpUrl = "https://api.vsellm.ru/v1"
    llm_model: str = Field(default="qwen/qwen3.7-flash", min_length=1)
    llm_api_key: SecretStr = SecretStr("")
    llm_max_steps: int = Field(default=10, ge=1)
    llm_timeout_seconds: float = Field(default=45, gt=0)
    app_timezone: str = "Europe/Moscow"

    @classmethod
    def from_env(cls, path: Path):
        values = {**dotenv_values(path, interpolate=False), **os.environ}
        settings = cls(**{name: values[name.upper()] for name in cls.model_fields if values.get(name.upper()) is not None})
        ZoneInfo(settings.app_timezone)
        return settings
