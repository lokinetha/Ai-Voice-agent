"""
Async database access and the combined schema metadata of all bounded contexts.
"""

from __future__ import annotations

import functools
import json
from contextlib import AbstractAsyncContextManager
from importlib import import_module

from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# Each context owns its own DeclarativeBase; table names are globally unique.
_BASES = (
    ("identity.infrastructure.persistence.sqlalchemy_user_repository", "Base"),
    ("organization.infrastructure.persistence.models", "OrgBase"),
    ("agent.infrastructure.persistence.models", "AgentBase"),
    ("playbook.infrastructure.persistence.models", "PlaybookBase"),
    ("prompt.infrastructure.persistence.models", "PromptBase"),
    ("knowledge.infrastructure.persistence.models", "KnowledgeBaseBase"),
    ("conversation.infrastructure.persistence.models", "ConversationBase"),
    ("processing.infrastructure.persistence.models", "ProcessingBase"),
    ("voice.infrastructure.persistence.models", "VoiceBase"),
    ("cloning.infrastructure.persistence.models", "CloningBase"),
)


def all_metadata() -> list[MetaData]:
    """Return the metadata of every context (used by Alembic and tests)."""
    return [getattr(import_module(module), base).metadata for module, base in _BASES]


class Database:
    """Owns the engine and hands out sessions."""

    def __init__(self, url: str, *, pooled: bool = True) -> None:
        options = {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 20} if pooled else {
            "poolclass": NullPool
        }
        self.engine = create_async_engine(
            url,
            # Unescaped, so that half an emoji is refused here like in a text column. PostgreSQL
            # would store the escaped form, and no response could contain it afterwards.
            json_serializer=functools.partial(json.dumps, ensure_ascii=False),
            **options,
        )
        self._factory = async_sessionmaker(self.engine, expire_on_commit=False)

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        """Open a session; uncommitted work is rolled back when it closes."""
        return self._factory()

    async def ping(self) -> None:
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def create_all(self) -> None:
        """Create the schema directly. Tests only: deployments use Alembic."""
        async with self.engine.begin() as connection:
            for metadata in all_metadata():
                await connection.run_sync(metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()
