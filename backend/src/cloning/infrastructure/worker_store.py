"""
SqlWorkerStore implementing WorkerStore on PostgreSQL.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from copy import copy

import asyncpg
from app.database import Database
from app.runtime import Runtime
from app.services.agent_assembly import AgentAssemblyService
from app.services.agent_blueprint import AgentBlueprint
from shared.kernel.value_objects import EntityId
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from cloning.application.ports import StoreUnavailableError
from cloning.domain.cloning_job import CloningError, CloningJob
from cloning.infrastructure.persistence.models import CloningJobModel
from cloning.infrastructure.persistence.sqlalchemy_cloning_job_repository import (
    IS_UNFINISHED,
    SqlAlchemyCloningJobRepository,
)

# Connection failures, and a server that is starting, stopping or crashed.
_OUTAGE_SQLSTATES = ("08", "57P")


@contextmanager
def _outage_reported() -> Iterator[None]:
    """Raise ``StoreUnavailableError`` for an outage, and any other error unchanged."""
    try:
        yield
    except (OSError, PoolTimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
        # SQLAlchemy wraps the driver's errors, except those raised while connecting.
        raise StoreUnavailableError(str(exc)) from exc
    except DBAPIError as exc:
        sqlstate = getattr(exc.orig, "sqlstate", None) or ""
        if exc.connection_invalidated or sqlstate.startswith(_OUTAGE_SQLSTATES):
            raise StoreUnavailableError(str(exc.orig)) from exc
        raise


class SqlWorkerStore:
    """Opens its own sessions, because a job outlives any request."""

    def __init__(self, database: Database, runtime: Runtime) -> None:
        self._database = database
        self._runtime = runtime

    @asynccontextmanager
    async def claim_next(self) -> AsyncIterator[CloningJob | None]:
        async with self._database.session() as session:
            waiting = await session.scalars(
                select(CloningJobModel.id).where(IS_UNFINISHED).order_by(CloningJobModel.created_at)
            )
            for job_id in waiting.all():
                # Held until this session closes, or its connection breaks.
                lock = func.pg_try_advisory_xact_lock(func.hashtextextended(job_id, 0))
                if not await session.scalar(select(lock)):
                    continue
                job = await SqlAlchemyCloningJobRepository(session).get_by_id(EntityId(job_id))
                if job is not None and not job.is_finished:
                    yield job
                    return
            yield None

    async def save(self, job: CloningJob) -> None:
        with _outage_reported():
            async with self._database.session() as session:
                await SqlAlchemyCloningJobRepository(session).update(job)
                await session.commit()

    async def build_agent(self, job: CloningJob, language: str) -> None:
        """Create the agent and complete the job in one transaction.

        A job that is interrupted here has no agent yet, and one that has an agent is finished,
        so repeating this step cannot create a second one.
        """
        with _outage_reported():
            await self._build_agent(job, language)

    async def _build_agent(self, job: CloningJob, language: str) -> None:
        async with self._database.engine.connect() as connection, connection.begin():
            # ``assemble`` commits its session. Joined like this, that ends a savepoint only.
            async with AsyncSession(
                connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            ) as session:
                result = await AgentAssemblyService(session, self._runtime).assemble(
                    workspace_id=job.workspace_id.value,
                    name=job.agent_name,
                    blueprint=AgentBlueprint.model_validate(job.blueprint),
                    language=language,
                )
                if result.is_failure:
                    raise CloningError(result.error.message)
                # A copy: if this transaction fails, the caller's job is still being built.
                completed = copy(job)
                completed.complete(result.value.id)
                await SqlAlchemyCloningJobRepository(session).update(completed)
                await session.commit()
