"""
AgentQuotaPort Interface for Agent Bounded Context.

Decouples agent creation from the Organization context, which owns the subscription plan.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from shared.kernel.result import Result
from shared.kernel.value_objects import WorkspaceId


class AgentQuotaPort(ABC):
    """Abstract port enforcing how many agents an organization's plan allows."""

    @abstractmethod
    async def reserve(self, workspace_id: WorkspaceId, pending: int = 0) -> Result[None]:
        """Check that one more agent fits into the plan of the workspace's organization.

        Until the surrounding transaction ends, concurrent reservations of the same
        organization wait, so parallel requests cannot exceed the limit together.

        Args:
            workspace_id: Where the agent is going to be created.
            pending: Number of further agents that are already being built.

        Returns:
            Success, or a PLAN_LIMIT_EXCEEDED / NOT_FOUND Error.
        """
        ...
