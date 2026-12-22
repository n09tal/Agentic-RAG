from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str  # owner account: migrations, imports, labeling, evaluations
    # The running backend's own accounts (db/migrations/0005_runtime_roles.sql). Unset, DATABASE_URL is used.
    readonly_database_url: str | None = None  # rag_readonly: the tools and the review pages
    session_database_url: str | None = None  # rag_session: conversations and product choices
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

    @property
    def reader_url(self) -> str:
        return self.readonly_database_url or self.database_url

    @property
    def session_url(self) -> str:
        return self.session_database_url or self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()
