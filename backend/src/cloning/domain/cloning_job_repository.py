"""
CloningJobRepository Domain Interface.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from shared.kernel.value_objects import EntityId, WorkspaceId

from cloning.domain.cloning_job import CloningJob


class JobAlreadyFinishedError(Exception):
    """The stored job was completed or failed by someone else."""


class CloningJobRepository(ABC):
    """Persistence of cloning jobs."""

    @abstractmethod
    async def get_by_id(self, id: EntityId) -> CloningJob | None: ...

    @abstractmethod
    async def find_by_workspace(self, workspace_id: WorkspaceId) -> list[CloningJob]:
        """Return the workspace's jobs, newest first."""
        ...

    @abstractmethod
    async def is_building(self, workspace_id: WorkspaceId, agent_name: str) -> bool:
        """Tell whether an unfinished job is going to create an agent with this name."""
        ...

    @abstractmethod
    async def count_unfinished(self, workspace_id: WorkspaceId) -> int:
        """Count the unfinished jobs in all workspaces of the workspace's organization."""
        ...

    @abstractmethod
    async def add(self, job: CloningJob) -> None: ...

    @abstractmethod
    async def update(self, job: CloningJob) -> None:
        """Store the current state of an unfinished job.

        Raises:
            JobAlreadyFinishedError: If the stored job is finished, which is final.
        """
        ...
