"""
PromptRepository Domain Interface for Prompt Bounded Context.
"""

from __future__ import annotations

from abc import abstractmethod

from shared.kernel.repository import Repository
from shared.kernel.value_objects import PromptId, WorkspaceId

from prompt.domain.entities.prompt import Prompt


class PromptRepository(Repository[Prompt, PromptId]):
    """Domain Repository Interface for Prompt Aggregate Root."""

    @abstractmethod
    async def find_by_workspace(
        self, workspace_id: WorkspaceId
    ) -> list[Prompt]:
        """Find all Prompts in target Workspace.

        Args:
            workspace_id: WorkspaceId value object.

        Returns:
            List of matching Prompt aggregate roots.
        """
        ...

    @abstractmethod
    async def find_published_version(
        self, prompt_id: PromptId, version_number: int
    ) -> Prompt | None:
        """Find a specific published version snapshot of a Prompt.

        Snapshots never change and stay readable after recompiling and after archiving.

        Args:
            prompt_id: PromptId value object.
            version_number: Target version number.

        Returns:
            Matching Prompt snapshot or None.
        """
        ...

    @abstractmethod
    async def find_latest_published(self, prompt_id: PromptId) -> Prompt | None:
        """Find the published version currently in use.

        A newer compilation that is not published yet is not part of it. An archived Prompt
        has none.

        Args:
            prompt_id: PromptId value object.

        Returns:
            Most recent published snapshot or None.
        """
        ...
