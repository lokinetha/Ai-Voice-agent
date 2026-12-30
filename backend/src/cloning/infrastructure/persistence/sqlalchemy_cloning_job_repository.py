"""
SQLAlchemy implementation of CloningJobRepository.
"""

from __future__ import annotations

from dataclasses import asdict

from shared.kernel.value_objects import EntityId, Timestamp, WorkspaceId
from sqlalchemy import column, exists, func, select, table
from sqlalchemy.ext.asyncio import AsyncSession

from cloning.domain.cloning_job import (
    FINISHED,
    CloningJob,
    CloningStatus,
    ConversationSource,
    SourceKind,
)
from cloning.domain.cloning_job_repository import (
    CloningJobRepository,
    JobAlreadyFinishedError,
)
from cloning.infrastructure.persistence.models import CloningJobModel

IS_UNFINISHED = CloningJobModel.status.not_in([status.value for status in FINISHED])
MAX_LISTED = 100
# Owned by the Organization context.
WORKSPACES = table("workspaces", column("id"), column("org_id"))


class SqlAlchemyCloningJobRepository(CloningJobRepository):
    """Stores each job in one row; the caller commits."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, id: EntityId) -> CloningJob | None:
        model = await self._session.get(CloningJobModel, id.value)
        return None if model is None else _to_job(model)

    async def find_by_workspace(self, workspace_id: WorkspaceId) -> list[CloningJob]:
        models = await self._session.scalars(
            select(CloningJobModel)
            .where(CloningJobModel.workspace_id == workspace_id.value)
            .order_by(CloningJobModel.created_at.desc())
            .limit(MAX_LISTED)
        )
        return [_to_job(model) for model in models]

    async def is_building(self, workspace_id: WorkspaceId, agent_name: str) -> bool:
        return bool(
            await self._session.scalar(
                select(
                    exists().where(
                        CloningJobModel.workspace_id == workspace_id.value,
                        CloningJobModel.agent_name == agent_name,
                        IS_UNFINISHED,
                    )
                )
            )
        )

    async def count_unfinished(self, workspace_id: WorkspaceId) -> int:
        organization = select(WORKSPACES.c.org_id).where(WORKSPACES.c.id == workspace_id.value)
        workspaces = select(WORKSPACES.c.id).where(
            WORKSPACES.c.org_id == organization.scalar_subquery()
        )
        count = await self._session.scalar(
            select(func.count())
            .select_from(CloningJobModel)
            .where(CloningJobModel.workspace_id.in_(workspaces), IS_UNFINISHED)
        )
        return count or 0

    async def add(self, job: CloningJob) -> None:
        model = CloningJobModel(
            id=job.id.value,
            workspace_id=job.workspace_id.value,
            agent_name=job.agent_name,
            language=job.language,
            created_at=job.created_at.value,
        )
        _write_state(model, job)
        self._session.add(model)

    async def update(self, job: CloningJob) -> None:
        # The lock makes the check hold until the caller commits.
        model = await self._session.get_one(
            CloningJobModel, job.id.value, with_for_update=True, populate_existing=True
        )
        if model.status in FINISHED:
            raise JobAlreadyFinishedError(job.id.value)
        _write_state(model, job)


def _write_state(model: CloningJobModel, job: CloningJob) -> None:
    model.status = job.status.value
    model.progress = job.progress
    model.sources = [asdict(source) for source in job.sources]
    model.blueprint = job.blueprint
    model.agent_id = job.agent_id
    model.error_message = job.error_message
    model.updated_at = job.updated_at.value


def _to_job(model: CloningJobModel) -> CloningJob:
    return CloningJob(
        id=EntityId(model.id),
        workspace_id=WorkspaceId(model.workspace_id),
        agent_name=model.agent_name,
        language=model.language,
        sources=[
            ConversationSource(**{**source, "kind": SourceKind(source["kind"])})
            for source in model.sources
        ],
        status=CloningStatus(model.status),
        progress=model.progress,
        blueprint=model.blueprint,
        agent_id=model.agent_id,
        error_message=model.error_message,
        created_at=Timestamp(model.created_at),
        updated_at=Timestamp(model.updated_at),
    )
