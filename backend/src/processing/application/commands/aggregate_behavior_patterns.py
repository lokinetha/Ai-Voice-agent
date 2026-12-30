"""
AggregateBehaviorPatterns Command and CommandHandler.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import ConversationId, EntityId, WorkspaceId

from processing.application.dto.conversation_analysis_dto import (
    ConversationPatternDTO,
)
from processing.application.mappers.conversation_analysis_mapper import (
    ConversationAnalysisMapper,
)
from processing.domain.entities.conversation_pattern import ConversationPattern
from processing.domain.repositories.conversation_analysis_repository import (
    ConversationAnalysisRepository,
)
from processing.domain.value_objects.confidence_score import ConfidenceScore


@dataclass(frozen=True)
class AggregateBehaviorPatternsCommand(Command):
    """Command requesting workspace-wide behavior pattern aggregation."""

    workspace_id: str


class AggregateBehaviorPatternsHandler(CommandHandler[AggregateBehaviorPatternsCommand, tuple[ConversationPatternDTO, ...]]):
    """Handler executing AggregateBehaviorPatternsCommand across completed workspace analyses."""

    def __init__(self, analysis_repository: ConversationAnalysisRepository) -> None:
        self._repo = analysis_repository

    async def handle(self, command: AggregateBehaviorPatternsCommand) -> Result[tuple[ConversationPatternDTO, ...]]:
        """Execute workspace pattern aggregation."""
        if not command.workspace_id:
            return Result.fail(Error("VALIDATION_ERROR", "Workspace ID cannot be empty"))

        analyses = await self._repo.find_by_workspace(WorkspaceId(command.workspace_id))
        groups: dict[tuple[str, str], list[ConversationPattern]] = defaultdict(list)
        seen: set[ConversationId] = set()
        for analysis in analyses:
            # Newest first: a repeated analysis replaces the earlier ones, unless it failed.
            if not analysis.status.is_completed or analysis.conversation_id in seen:
                continue
            seen.add(analysis.conversation_id)
            for pattern in analysis.patterns:
                key = (pattern.category.category.value, pattern.pattern_name.casefold())
                groups[key].append(pattern)

        merged = sorted(map(_merge, groups.values()), key=lambda p: p.frequency, reverse=True)
        return Result.ok(tuple(ConversationAnalysisMapper.to_pattern_dto(p) for p in merged))


def _merge(patterns: list[ConversationPattern]) -> ConversationPattern:
    """Combine occurrences of the same pattern in different conversations."""
    frequency = sum(p.frequency for p in patterns)
    return ConversationPattern(
        id=EntityId(),
        pattern_name=patterns[0].pattern_name,
        category=patterns[0].category,
        description=patterns[0].description,
        frequency=frequency,
        confidence=ConfidenceScore(
            min(1.0, sum(p.confidence.value * p.frequency for p in patterns) / frequency)
        ),
        sample_signal_ids=[id_ for p in patterns for id_ in p.sample_signal_ids],
        conversation_references=list(
            dict.fromkeys(ref for p in patterns for ref in p.conversation_references)
        ),
    )
