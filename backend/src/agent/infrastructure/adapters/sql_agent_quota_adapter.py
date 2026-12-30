"""
SqlAgentQuotaAdapter implementing AgentQuotaPort on the Organization context's tables.
"""

from __future__ import annotations

from shared.kernel.result import Error, Result
from shared.kernel.value_objects import WorkspaceId
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.ports.agent_quota_port import AgentQuotaPort


class SqlAgentQuotaAdapter(AgentQuotaPort):
    """Compares the organization's agents, archived ones excluded, with its plan."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def reserve(self, workspace_id: WorkspaceId, pending: int = 0) -> Result[None]:
        """Lock the organization and check that one more agent fits into its plan."""
        plan = (
            await self._session.execute(
                text(
                    "SELECT o.id, o.plan_max_agents FROM organizations o "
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
                "SELECT count(*) FROM agents a JOIN workspaces w ON w.id = a.workspace_id "
                "WHERE w.org_id = :org_id AND a.status <> 'ARCHIVED'"
            ),
            {"org_id": plan.id},
        )
        if in_use + pending >= plan.plan_max_agents:
            return Result.fail(
                Error(
                    "PLAN_LIMIT_EXCEEDED",
                    f"Your plan allows {plan.plan_max_agents} agents"
                    f"{', counting those being built now' if pending else ''}. "
                    "Archive an agent or upgrade the plan to add another one.",
                    {"max_agents": plan.plan_max_agents, "agents_in_use": in_use},
                )
            )
        return Result.ok(None)
