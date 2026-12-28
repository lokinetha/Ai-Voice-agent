"""
Cloning Bounded Context Dependency Injection Bootstrap.
"""

from __future__ import annotations

from agent.infrastructure.adapters.sql_agent_quota_adapter import SqlAgentQuotaAdapter
from agent.infrastructure.persistence.sqlalchemy_agent_repository import (
    SqlAlchemyAgentRepository,
)
from app.database import Database
from app.runtime import Runtime
from identity.bootstrap.dependency_injection import SqlAlchemyUnitOfWork
from sqlalchemy.ext.asyncio import AsyncSession

from cloning.application.cloning_service import CloningService
from cloning.application.cloning_worker import CloningWorker
from cloning.infrastructure.persistence.sqlalchemy_cloning_job_repository import (
    SqlAlchemyCloningJobRepository,
)
from cloning.infrastructure.worker_store import SqlWorkerStore


def create_cloning_service(session: AsyncSession, runtime: Runtime) -> CloningService:
    """Build the service for one request."""
    return CloningService(
        jobs=SqlAlchemyCloningJobRepository(session),
        agents=SqlAlchemyAgentRepository(session),
        quota=SqlAgentQuotaAdapter(session),
        storage=runtime.object_storage,
        unit_of_work=SqlAlchemyUnitOfWork(session),
    )


def create_cloning_worker(database: Database, runtime: Runtime) -> CloningWorker:
    """Build the worker of this process."""
    return CloningWorker(SqlWorkerStore(database, runtime), runtime)
