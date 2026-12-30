"""
SqlPromptUsageAdapter implementing PromptUsagePort on the Agent context's table.
"""

from __future__ import annotations

from shared.kernel.value_objects import PromptId, WorkspaceId
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prompt.domain.ports.prompt_usage_port import PromptUsagePort


class SqlPromptUsageAdapter(PromptUsagePort):
    """Looks for published agents in the prompt's workspace."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def published_agent_using(
        self, workspace_id: WorkspaceId, prompt_id: PromptId
    ) -> str | None:
        """Return the name of a published agent with this prompt, or None if there is none."""
        return await self._session.scalar(
            text(
                "SELECT name FROM agents WHERE workspace_id = :workspace_id "
                "AND prompt_id = :prompt_id AND status = 'PUBLISHED' ORDER BY name LIMIT 1"
            ),
            {"workspace_id": workspace_id.value, "prompt_id": prompt_id.value},
        )
