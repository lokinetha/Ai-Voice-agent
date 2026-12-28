"""
SqlAgentConfigReaderAdapter implementing AgentConfigReaderPort on the Agent context's tables.
"""

from __future__ import annotations

from agent.domain.value_objects.agent_status import AgentStatusType
from agent.infrastructure.persistence.models import (
    AgentLLMConfigModel,
    AgentMemoryConfigModel,
    AgentModel,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_runtime.application.dto.agent_runtime_dto import AgentConfigDTO
from agent_runtime.application.ports.agent_config_reader_port import (
    AgentConfigReaderPort,
)

# Agents may configure any window size; this keeps one reply from loading a whole call history.
MAX_HISTORY_WINDOW = 100


class SqlAgentConfigReaderAdapter(AgentConfigReaderPort):
    """Reads only the agent settings a turn needs. Published agents are the active ones."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_agent_config(self, workspace_id: str, agent_id: str) -> AgentConfigDTO | None:
        """Load the agent, or ``None`` if the workspace has no such agent."""
        result = await self._session.execute(
            select(
                AgentModel.name,
                AgentModel.status,
                AgentLLMConfigModel.model,
                AgentLLMConfigModel.temperature,
                AgentLLMConfigModel.max_tokens,
                AgentMemoryConfigModel.short_term_window_size,
            )
            .join(AgentLLMConfigModel, AgentLLMConfigModel.agent_id == AgentModel.id)
            .join(AgentMemoryConfigModel, AgentMemoryConfigModel.agent_id == AgentModel.id)
            .where(AgentModel.id == agent_id, AgentModel.workspace_id == workspace_id)
        )
        row = result.one_or_none()
        if row is None:
            return None
        return AgentConfigDTO(
            agent_id=agent_id,
            workspace_id=workspace_id,
            name=row.name,
            is_active=row.status == AgentStatusType.PUBLISHED,
            model_name=row.model,
            temperature=row.temperature,
            max_output_tokens=row.max_tokens,
            history_window=min(row.short_term_window_size, MAX_HISTORY_WINDOW),
        )
