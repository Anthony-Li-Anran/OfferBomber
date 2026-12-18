"""Alembic environment for OfferBomber v1.0.

URL resolution precedence:
1. OFFERBOMBER_DB_URL environment variable
2. Explicit sqlalchemy.url passed programmatically or via Alembic (-x / config)
3. ./config.yaml storage.db_path (when present in cwd)
4. alembic.ini default (sqlite:///.offerbomber/offerbomber.db)
"""

from __future__ import annotations

import os
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from offerbomber.config import load_settings
from offerbomber.storage.base import _sqlite_path_to_url
from offerbomber.storage.models import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

_DEFAULT_INI_URL = "sqlite:///.offerbomber/offerbomber.db"


def _resolve_url() -> str:
    env_url = os.environ.get("OFFERBOMBER_DB_URL")
    if env_url:
        if env_url.startswith("sqlite") or "://" not in env_url:
            return _sqlite_path_to_url(env_url)
        return env_url

    configured_url = config.get_main_option("sqlalchemy.url")
    if configured_url and configured_url != _DEFAULT_INI_URL:
        if configured_url.startswith("sqlite") or "://" not in configured_url:
            return _sqlite_path_to_url(configured_url)
        return configured_url

    config_path = Path.cwd() / "config.yaml"
    if config_path.is_file():
        settings = load_settings(config_path)
        return _sqlite_path_to_url(settings.storage.db_path)

    return _sqlite_path_to_url(".offerbomber/offerbomber.db")


config.set_main_option("sqlalchemy.url", _resolve_url())
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
