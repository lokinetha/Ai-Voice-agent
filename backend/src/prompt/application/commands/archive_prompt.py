"""
ArchivePrompt Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import PromptId

from prompt.application.dto.prompt_dto import PromptDTO
from prompt.application.mappers.prompt_mapper import PromptMapper
from prompt.domain.ports.prompt_usage_port import PromptUsagePort
from prompt.domain.repositories.prompt_repository import PromptRepository


@dataclass(frozen=True)
class ArchivePromptCommand(Command):
    """Command requesting Prompt archiving."""

    prompt_id: str
    reason: str = ""


class ArchivePromptHandler(CommandHandler[ArchivePromptCommand, PromptDTO]):
    """Handler executing ArchivePromptCommand."""

    def __init__(
        self,
        prompt_repository: PromptRepository,
        prompt_usage: PromptUsagePort,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._repo = prompt_repository
        self._prompt_usage = prompt_usage
        self._uow = unit_of_work

    async def handle(self, command: ArchivePromptCommand) -> Result[PromptDTO]:
        """Execute Prompt archiving."""
        prompt = await self._repo.get_by_id(PromptId(command.prompt_id))
        if prompt is None:
            return Result.fail(Error("NOT_FOUND", f"Prompt '{command.prompt_id}' not found"))

        # Callers of a live agent must not lose its prompt.
        agent_name = await self._prompt_usage.published_agent_using(prompt.workspace_id, prompt.id)
        if agent_name is not None:
            return Result.fail(
                Error(
                    "CONFLICT",
                    f"The published agent '{agent_name}' uses this prompt. Give the agent another "
                    "prompt or archive the agent first.",
                )
            )

        arch_res = prompt.archive(reason=command.reason)
        if arch_res.is_failure:
            return Result.fail(arch_res.error)

        async with self._uow:
            await self._repo.save(prompt)
            await self._uow.commit()

        return Result.ok(PromptMapper.to_dto(prompt))
