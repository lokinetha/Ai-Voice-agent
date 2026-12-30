"""
SqlDocumentQuotaAdapter implementing DocumentQuotaPort on the Organization context's tables.
"""

from __future__ import annotations

from shared.kernel.result import Error, Result
from shared.kernel.value_objects import WorkspaceId
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from knowledge.domain.ports.document_quota_port import DocumentQuotaPort


class SqlDocumentQuotaAdapter(DocumentQuotaPort):
    """Compares the documents in all of the organization's workspaces with its plan."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def reserve(self, workspace_id: WorkspaceId) -> Result[None]:
        """Lock the organization and check that one more document fits into its plan."""
        plan = (
            await self._session.execute(
                text(
                    "SELECT o.id, o.plan_max_kb_documents FROM organizations o "
                    "JOIN workspaces w ON w.org_id = o.id "
                    "WHERE w.id = :workspace_id FOR NO KEY UPDATE OF o"
                ),
                {"workspace_id": workspace_id.value},
            )
        ).one_or_none()
        if plan is None:
            return Result.fail(Error("NOT_FOUND", f"Workspace '{workspace_id.value}' not found"))

        in_use = await self._session.scalar(
            text(
                "SELECT count(*) FROM knowledge_documents d "
                "JOIN knowledge_bases k ON k.id = d.kb_id "
                "JOIN workspaces w ON w.id = k.workspace_id "
                "WHERE w.org_id = :org_id"
            ),
            {"org_id": plan.id},
        )
        if in_use >= plan.plan_max_kb_documents:
            return Result.fail(
                Error(
                    "PLAN_LIMIT_EXCEEDED",
                    f"Your plan allows {plan.plan_max_kb_documents} knowledge documents. "
                    "Delete a document or upgrade the plan to add another one.",
                    {"max_documents": plan.plan_max_kb_documents, "documents_in_use": in_use},
                )
            )
        return Result.ok(None)
