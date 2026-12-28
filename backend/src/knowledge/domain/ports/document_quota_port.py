"""
DocumentQuotaPort Interface for Knowledge Bounded Context.

Decouples document registration from the Organization context, which owns the subscription plan.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from shared.kernel.result import Result
from shared.kernel.value_objects import WorkspaceId


class DocumentQuotaPort(ABC):
    """Abstract port enforcing how many documents an organization's plan allows."""

    @abstractmethod
    async def reserve(self, workspace_id: WorkspaceId) -> Result[None]:
        """Check that one more document fits into the plan of the workspace's organization.

        Until the surrounding transaction ends, concurrent reservations of the same
        organization wait, so parallel uploads cannot exceed the limit together.

        Returns:
            Success, or a PLAN_LIMIT_EXCEEDED / NOT_FOUND Error.
        """
        ...
