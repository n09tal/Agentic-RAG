from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.6-flash"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = 1536
    snapshot_id: str = "demo-v1"
    label_version: str = "aspects-v1/gemini-3.6-flash"
    tool_transport: Literal["local", "mcp"] = "mcp"
    tool_timeout_seconds: float = 30
    model_timeout_seconds: float = 40
    agent_timeout_seconds: float = 90


@lru_cache
def get_settings() -> Settings:
    return Settings()
