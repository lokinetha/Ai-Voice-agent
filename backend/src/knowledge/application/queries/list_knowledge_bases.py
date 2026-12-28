"""
ListKnowledgeBases Query and QueryHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import WorkspaceId

from knowledge.application.dto.knowledge_dto import KnowledgeBaseDTO
from knowledge.application.mappers.knowledge_mapper import KnowledgeMapper
from knowledge.domain.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)


@dataclass(frozen=True)
class ListKnowledgeBasesQuery(Query):
    """Query requesting all KnowledgeBases of a workspace."""

    workspace_id: str


class ListKnowledgeBasesHandler(
    QueryHandler[ListKnowledgeBasesQuery, tuple[KnowledgeBaseDTO, ...]]
):
    """Handler executing ListKnowledgeBasesQuery."""

    def __init__(self, kb_repository: KnowledgeBaseRepository) -> None:
        self._kb_repo = kb_repository

    async def handle(self, query: ListKnowledgeBasesQuery) -> Result[tuple[KnowledgeBaseDTO, ...]]:
        """Execute ListKnowledgeBasesQuery."""
        if not query.workspace_id:
            return Result.fail(Error("VALIDATION_ERROR", "Workspace ID cannot be empty"))

        kbs = await self._kb_repo.find_by_workspace(WorkspaceId(query.workspace_id))
        return Result.ok(tuple(KnowledgeMapper.to_kb_dto(kb) for kb in kbs))
