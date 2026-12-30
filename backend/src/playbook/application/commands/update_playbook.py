"""
UpdatePlaybook Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import PlaybookId

from playbook.application.commands.playbook_content import PlaybookContent, build_persona
from playbook.application.dto.playbook_dto import PlaybookDTO
from playbook.application.mappers.playbook_mapper import PlaybookMapper
from playbook.domain.repositories.playbook_repository import PlaybookRepository
from playbook.domain.value_objects.communication_style import (
    FormalityLevel,
    PacingType,
    ToneType,
)
from playbook.domain.value_objects.success_criteria import SuccessCriteria


@dataclass(frozen=True)
class UpdatePlaybookCommand(Command):
    """Command requesting Playbook update.

    An omitted persona, style value, success criterion or content part stays as it is.
    """

    playbook_id: str
    name: str
    description: str = ""
    persona_name: str = ""
    persona_role: str = ""
    persona_description: str = ""
    persona_industry: str = ""
    tone: str | None = None
    formality: str | None = None
    pacing: str | None = None
    primary_metric: str | None = None
    target_value: float | None = None
    content: PlaybookContent = field(default_factory=PlaybookContent)


class UpdatePlaybookHandler(CommandHandler[UpdatePlaybookCommand, PlaybookDTO]):
    """Handler executing UpdatePlaybookCommand."""

    def __init__(
        self,
        playbook_repository: PlaybookRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._repo = playbook_repository
        self._uow = unit_of_work

    async def handle(self, command: UpdatePlaybookCommand) -> Result[PlaybookDTO]:
        """Execute Playbook update."""
        pb = await self._repo.get_by_id(PlaybookId(command.playbook_id))
        if pb is None:
            return Result.fail(Error("NOT_FOUND", f"Playbook '{command.playbook_id}' not found"))

        meta_res = pb.update_metadata(command.name, command.description)
        if meta_res.is_failure:
            return Result.fail(meta_res.error)

        persona = build_persona(
            command.persona_name,
            command.persona_role,
            command.persona_description,
            command.persona_industry,
        )
        if persona.is_failure:
            return Result.fail(persona.error)
        if persona.value is not None:
            pb.set_persona(persona.value)

        if command.tone or command.formality or command.pacing:
            style = pb.communication_style
            try:
                style = replace(
                    style,
                    tone=ToneType(command.tone.upper()) if command.tone else style.tone,
                    formality=FormalityLevel(command.formality.upper())
                    if command.formality
                    else style.formality,
                    pacing=PacingType(command.pacing.upper()) if command.pacing else style.pacing,
                )
            except ValueError as err:
                return Result.fail(Error("VALIDATION_ERROR", str(err)))
            pb.set_communication_style(style)

        if command.primary_metric is not None or command.target_value is not None:
            current = pb.success_criteria
            metric, target = command.primary_metric, command.target_value
            if metric is None:
                metric = current.primary_metric if current else ""
            if target is None:
                target = current.target_value if current else 0.0
            try:
                criteria = (
                    replace(current, primary_metric=metric, target_value=target)
                    if current
                    else SuccessCriteria(primary_metric=metric, target_value=target)
                )
            except ValueError as err:
                return Result.fail(Error("VALIDATION_ERROR", str(err)))
            pb.set_success_criteria(criteria)

        content_res = command.content.apply_to(pb)
        if content_res.is_failure:
            return Result.fail(content_res.error)

        async with self._uow:
            await self._repo.save(pb)
            await self._uow.commit()

        return Result.ok(PlaybookMapper.to_dto(pb))
