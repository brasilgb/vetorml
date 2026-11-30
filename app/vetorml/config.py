from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    """Configuração lida do ambiente (prefixo VETORML_). Senhas vêm de arquivos (Docker secrets)."""

    model_config = SettingsConfigDict(env_prefix="VETORML_", extra="ignore")

    db_host: str = "db"
    db_port: int = 5432
    db_name: str = "vetorml"
    db_user: str = "vetorml_api"
    db_password_file: Path = Path("/run/secrets/vetorml_api_password")

    db_connect_timeout_s: int = Field(default=3, ge=1, le=30)
    db_statement_timeout_ms: int = Field(default=5000, ge=100, le=120000)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_pool_timeout_s: int = Field(default=5, ge=1, le=60)

    log_level: str = "INFO"

    def db_password(self) -> str:
        return self.db_password_file.read_text(encoding="utf-8").strip()

    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
