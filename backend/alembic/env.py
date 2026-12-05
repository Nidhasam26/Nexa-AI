"""Alembic migration environment wired to Nexa-AI settings and ORM metadata."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from nexa_ai.core.config import get_settings
from nexa_ai.core.models import discover_models
from nexa_ai.core.orm import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Import every domain module's `models` submodule before exposing metadata to Alembic.
discover_models()
target_metadata = Base.metadata


def _get_database_url() -> str:
    settings = get_settings()
    if settings.database_url is None or not settings.database_url.get_secret_value().strip():
        raise RuntimeError(
            "NEXA_DATABASE_URL must be set before running Alembic database migrations."
        )
    return settings.database_url.get_secret_value()


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode without opening a DB connection."""
    url = _get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using a SQLAlchemy Engine."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _get_database_url()

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
