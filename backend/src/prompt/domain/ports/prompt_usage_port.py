"""
PromptUsagePort Interface for Prompt Bounded Context.

Decouples archiving a prompt from the Agent context, whose live agents may depend on it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from shared.kernel.value_objects import PromptId, WorkspaceId


class PromptUsagePort(ABC):
    """Abstract port telling which agents need a prompt."""

    @abstractmethod
    async def published_agent_using(
        self, workspace_id: WorkspaceId, prompt_id: PromptId
    ) -> str | None:
        """Return the name of a published agent with this prompt, or None if there is none."""
        ...
