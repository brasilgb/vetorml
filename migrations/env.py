from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, text

from vetorml.config import Settings
from vetorml.models import SCHEMA, Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_online() -> None:
    # Roda com a credencial de migração (VETORML_DB_USER/VETORML_DB_PASSWORD_FILE do container migrate).
    settings = Settings()
    engine = create_engine(settings.database_url(), connect_args={"connect_timeout": settings.db_connect_timeout_s})
    with engine.connect() as connection:
        connection.execute(text(f"SET search_path TO {SCHEMA}, public"))
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=SCHEMA,
            include_schemas=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        connection.commit()


if context.is_offline_mode():
    raise SystemExit("modo offline não suportado")
run_migrations_online()
