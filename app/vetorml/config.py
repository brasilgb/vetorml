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

    # Embeddings (VETORML-02). O modelo fica dentro da imagem, verificado por SHA-256 no carregamento.
    embedding_model: str = "multilingual-e5-small"
    model_dir: Path = Path("/srv/vetorml/models")
    embed_threads: int = Field(default=1, ge=1, le=8)
    embed_batch_size: int = Field(default=8, ge=1, le=64)
    preload_model: bool = True

    # Ingestão
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    extract_timeout_s: int = Field(default=60, ge=5, le=600)
    extract_memory_mb: int = Field(default=768, ge=128, le=4096)
    max_chunks_per_document: int = Field(default=5000, ge=10, le=50000)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    job_lease_s: int = Field(default=900, ge=60, le=7200)
    worker_poll_s: float = Field(default=2.0, ge=0.2, le=60)

    # Busca. Limiares calibrados no conjunto de avaliação (docs/VETORML-02.md). Não são probabilidades.
    search_candidates: int = Field(default=40, ge=5, le=200)
    search_min_similarity: float = Field(default=0.86, ge=0, le=1)
    search_min_similarity_lexical: float = Field(default=0.83, ge=0, le=1)
    search_min_lexical_coverage: float = Field(default=0.34, ge=0, le=1)
    # VETORML-10: perfil calibrado para o Manual do VetorLeads (docs/VETORML-10.md). Os padrões mantêm a regra
    # anterior porque a calibração é específica do corpus (no corpus fictício dos testes ela abstém demais).
    # Perfil do manual: MIN_SIMILARITY=0.865, MIN_LEXICAL_COVERAGE=0.67, MIN_MAIN_COVERAGE=0.34, IGNORE_GENERIC=true.
    search_min_main_coverage: float = Field(default=0.0, ge=0, le=1)
    search_ignore_generic_lexemes: bool = False
    # VETORML-13: compreensão da consulta (abreviações, correção pelo vocabulário das bases, sinônimos por
    # aplicação) e peso do título/palavras-chave no ranking. Desligados por padrão: o perfil publicado não muda.
    search_query_expansion: bool = False
    search_typo_correction: bool = True
    search_title_weight: float = Field(default=0.0, ge=0, le=0.1)

    # Classificação (VETORML-03). Limiares de decisão ficam na versão ativa do classificador (banco).
    classify_use_embeddings: bool = True
    classifier_name: str = "vetorml-intent"
    supervised_artifact: Path | None = None
    supervised_sha256: str | None = None

    generative_enabled: bool = False
    generative_provider: str = "simulated"
    generative_timeout_s: float = Field(default=1.0, gt=0, le=10)
    generative_max_tokens: int = Field(default=256, ge=32, le=1024)

    # Limites de requisição por credencial (por minuto, por processo da API).
    rate_search_per_min: int = Field(default=120, ge=1)
    rate_classify_per_min: int = Field(default=300, ge=1)
    rate_write_per_min: int = Field(default=30, ge=1)
    rate_read_per_min: int = Field(default=300, ge=1)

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
