"""
CreateAgent Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import WorkspaceId

from agent.application.agent_defaults import AgentDefaults
from agent.application.dto.agent_dto import AgentDTO
from agent.application.mappers.agent_mapper import AgentMapper
from agent.domain.factories.agent_factory import AgentFactory
from agent.domain.ports.agent_quota_port import AgentQuotaPort
from agent.domain.repositories.agent_repository import AgentRepository
from agent.domain.value_objects.agent_llm_config import AgentLLMConfig
from agent.domain.value_objects.agent_type import AgentCategory, AgentType
from agent.domain.value_objects.agent_voice_config import AgentVoiceConfig


@dataclass(frozen=True)
class CreateAgentCommand(Command):
    """Command requesting new Agent aggregate creation."""

    workspace_id: str
    name: str
    agent_type: str = "SALES"
    language: str | None = None


class CreateAgentHandler(CommandHandler[CreateAgentCommand, AgentDTO]):
    """Handler executing CreateAgentCommand."""

    def __init__(
        self,
        agent_repository: AgentRepository,
        quota: AgentQuotaPort,
        defaults: AgentDefaults,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._agent_repo = agent_repository
        self._quota = quota
        self._defaults = defaults
        self._uow = unit_of_work

    async def handle(self, command: CreateAgentCommand) -> Result[AgentDTO]:
        """Execute Agent creation while enforcing the plan limit and unique workspace names.

        Args:
            command: CreateAgentCommand instance.

        Returns:
            Result wrapping AgentDTO on success, or Error on failure.
        """
        if not command.name or not command.name.strip():
            return Result.fail(Error("VALIDATION_ERROR", "Agent name cannot be empty"))

        try:
            a_type = AgentType(AgentCategory(command.agent_type.upper()))
        except ValueError:
            return Result.fail(Error("VALIDATION_ERROR", f"Invalid agent_type: {command.agent_type}"))

        language = self._defaults.resolve_language(command.language)
        if language.is_failure:
            return Result.fail(language.error)

        ws_id = WorkspaceId(command.workspace_id)

        quota = await self._quota.reserve(ws_id)
        if quota.is_failure:
            return Result.fail(quota.error)

        # Invariant check: Agent name must be unique within a Workspace
        existing = await self._agent_repo.get_by_workspace_and_name(ws_id, command.name.strip())
        if existing is not None:
            return Result.fail(
                Error(
                    "CONFLICT",
                    f"An Agent with name '{command.name.strip()}' already exists in workspace {command.workspace_id}",
                )
            )

        agent = AgentFactory.create(
            workspace_id=ws_id,
            name=command.name,
            agent_type=a_type,
            voice_config=AgentVoiceConfig(language=language.value),
            llm_config=AgentLLMConfig(model=self._defaults.llm_model),
        )

        async with self._uow:
            await self._agent_repo.save(agent)
            await self._uow.commit()

        return Result.ok(AgentMapper.to_dto(agent))
