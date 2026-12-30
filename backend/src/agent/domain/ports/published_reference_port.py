"""
PublishedReferencePort Interface for Agent Bounded Context.

Decouples Agent publishing from the Playbook and Prompt aggregates.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from shared.kernel.value_objects import PlaybookId, PromptId, WorkspaceId


class PublishedReferencePort(ABC):
    """Abstract port answering whether a Playbook or Prompt can serve a live agent."""

    @abstractmethod
    async def playbook_workspace(self, playbook_id: PlaybookId) -> WorkspaceId | None:
        """Workspace owning the Playbook, or None if it has no published version in use."""
        ...

    @abstractmethod
    async def prompt_workspace(self, prompt_id: PromptId) -> WorkspaceId | None:
        """Workspace owning the Prompt, or None if it has no published version in use."""
        ...
