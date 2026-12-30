"""
PublishedReferenceAdapter implementing PublishedReferencePort.

Adapts the Playbook and Prompt repositories to what Agent publishing needs to know.
"""

from __future__ import annotations

from playbook.domain.repositories.playbook_repository import PlaybookRepository
from prompt.domain.repositories.prompt_repository import PromptRepository
from shared.kernel.value_objects import PlaybookId, PromptId, WorkspaceId

from agent.domain.ports.published_reference_port import PublishedReferencePort


class PublishedReferenceAdapter(PublishedReferencePort):
    """Adapter bridging the Playbook and Prompt repositories to PublishedReferencePort."""

    def __init__(
        self,
        playbook_repository: PlaybookRepository,
        prompt_repository: PromptRepository,
    ) -> None:
        self._playbook_repo = playbook_repository
        self._prompt_repo = prompt_repository

    async def playbook_workspace(self, playbook_id: PlaybookId) -> WorkspaceId | None:
        """Workspace owning the Playbook, or None if it has no published version in use."""
        playbook = await self._playbook_repo.find_latest_published(playbook_id)
        return playbook.workspace_id if playbook else None

    async def prompt_workspace(self, prompt_id: PromptId) -> WorkspaceId | None:
        """Workspace owning the Prompt, or None if it has no published version in use."""
        prompt = await self._prompt_repo.find_latest_published(prompt_id)
        return prompt.workspace_id if prompt else None
