"""
SqlPublishedPromptReaderAdapter implementing PublishedPromptReaderPort on the Agent and Prompt
contexts.
"""

from __future__ import annotations

from agent.infrastructure.persistence.models import AgentModel
from prompt.infrastructure.persistence.sqlalchemy_prompt_repository import (
    SqlAlchemyPromptRepository,
)
from shared.kernel.value_objects import PromptId, WorkspaceId
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_runtime.application.dto.agent_runtime_dto import PublishedPromptDTO
from agent_runtime.application.ports.published_prompt_reader_port import (
    PublishedPromptReaderPort,
)


class SqlPublishedPromptReaderAdapter(PublishedPromptReaderPort):
    """Reads the published version of the prompt an agent refers to."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_published_prompt(
        self, workspace_id: str, agent_id: str
    ) -> PublishedPromptDTO | None:
        """Load the version in use; edits that are not published yet do not affect calls."""
        prompt_id = await self._session.scalar(
            select(AgentModel.prompt_id).where(
                AgentModel.id == agent_id, AgentModel.workspace_id == workspace_id
            )
        )
        if prompt_id is None:
            return None
        prompt = await SqlAlchemyPromptRepository(self._session).find_latest_published(
            PromptId(prompt_id)
        )
        if prompt is None or prompt.workspace_id != WorkspaceId(workspace_id):
            return None
        return PublishedPromptDTO(
            prompt_id=prompt_id,
            agent_id=agent_id,
            workspace_id=workspace_id,
            version=prompt.version_info.version_number,
            compiled_template=prompt.compiled_prompt_text,
        )
