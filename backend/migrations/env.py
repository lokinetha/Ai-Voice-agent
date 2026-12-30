"""Alembic environment: migrates the combined schema of all bounded contexts."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from app.database import all_metadata
from shared.config.settings import settings
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

if context.config.config_file_name is not None:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

target_metadata = all_metadata()


def database_url() -> str:
    if not settings.database_url:
        raise SystemExit("DATABASE_URL is required")
    return settings.database_url


def run_migrations_offline() -> None:
    """Write the SQL to stdout instead of executing it (``alembic upgrade head --sql``)."""
    context.configure(
        url=database_url(), target_metadata=target_metadata, compare_type=True, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url(), poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(migrate)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
