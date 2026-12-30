"""
CloningService: starts cloning jobs and reports on them.
"""

from __future__ import annotations

from collections.abc import AsyncIterable
from dataclasses import dataclass

from agent.domain.ports.agent_quota_port import AgentQuotaPort
from agent.domain.repositories.agent_repository import AgentRepository
from processing.domain.ports.object_storage_port import ObjectStoragePort
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import EntityId, WorkspaceId

from cloning.application.source_files import bucket_of, delete_files
from cloning.domain.cloning_job import CloningJob, ConversationSource, SourceKind
from cloning.domain.cloning_job_repository import CloningJobRepository


@dataclass(frozen=True)
class UploadedFile:
    """A file whose type has been verified."""

    file_name: str
    kind: SourceKind
    content: bytes


class CloningService:
    """Use cases of the cloning API; the work itself is done by the CloningWorker."""

    def __init__(
        self,
        jobs: CloningJobRepository,
        agents: AgentRepository,
        quota: AgentQuotaPort,
        storage: ObjectStoragePort,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._jobs = jobs
        self._agents = agents
        self._quota = quota
        self._storage = storage
        self._uow = unit_of_work

    async def start(
        self,
        workspace_id: str,
        agent_name: str,
        language: str,
        files: AsyncIterable[UploadedFile],
    ) -> Result[CloningJob]:
        """Store the files and queue a job. ``files`` is read one at a time to save memory."""
        workspace = WorkspaceId(workspace_id)
        allowed = await self._check_agent_can_be_created(workspace, agent_name)
        # Ends the transaction: storing the files may take a while.
        await self._uow.commit()
        if allowed.is_failure:
            return Result.fail(allowed.error)

        job_id = EntityId()
        sources: list[ConversationSource] = []
        try:
            async for file in files:
                key = f"cloning/{job_id}/{len(sources) + 1}"
                sources.append(ConversationSource(file.file_name, key, file.kind))
                await self._storage.store_object(bucket_of(workspace), key, file.content)
            job = CloningJob(
                id=job_id,
                workspace_id=workspace,
                agent_name=agent_name,
                language=language,
                sources=sources,
            )
            # Again, because other jobs may have been queued since. This time the reservation holds
            # until the job is committed.
            allowed = await self._check_agent_can_be_created(workspace, agent_name)
            if allowed.is_failure:
                await delete_files(self._storage, workspace, sources)
                return Result.fail(allowed.error)
            await self._jobs.add(job)
            await self._uow.commit()
        except BaseException:
            await delete_files(self._storage, workspace, sources)
            raise
        return Result.ok(job)

    async def get(self, job_id: str) -> Result[CloningJob]:
        job = await self._jobs.get_by_id(EntityId(job_id))
        if job is None:
            return Result.fail(Error("NOT_FOUND", f"Cloning job '{job_id}' not found"))
        return Result.ok(job)

    async def list_for_workspace(self, workspace_id: str) -> list[CloningJob]:
        return await self._jobs.find_by_workspace(WorkspaceId(workspace_id))

    async def _check_agent_can_be_created(
        self, workspace_id: WorkspaceId, agent_name: str
    ) -> Result[None]:
        """Refuse now what would otherwise fail after the recordings have been processed."""
        quota = await self._quota.reserve(workspace_id)
        if quota.is_success:
            # Counted only now: until the reservation ends, no job can be added or completed.
            pending = await self._jobs.count_unfinished(workspace_id)
            quota = await self._quota.reserve(workspace_id, pending)
        if quota.is_failure:
            return quota
        if await self._agents.get_by_workspace_and_name(workspace_id, agent_name) is not None:
            return Result.fail(
                Error("CONFLICT", f"An agent with the name '{agent_name}' already exists")
            )
        if await self._jobs.is_building(workspace_id, agent_name):
            return Result.fail(
                Error("CONFLICT", f"An agent with the name '{agent_name}' is already being built")
            )
        return Result.ok(None)
