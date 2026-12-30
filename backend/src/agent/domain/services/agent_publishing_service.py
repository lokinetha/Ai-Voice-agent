"""
AgentPublishingService Domain Service for Agent Bounded Context.

Validates publishing preconditions and coordinates Agent publishing domain logic.
"""

from __future__ import annotations

from shared.kernel.domain_service import DomainService
from shared.kernel.result import Error, Result

from agent.domain.entities.agent import Agent
from agent.domain.ports.published_reference_port import PublishedReferencePort
from agent.domain.specifications.publishable_agent_spec import PublishableAgentSpec


class AgentPublishingService(DomainService):
    """Domain Service verifying Agent publishing eligibility."""

    def __init__(self, references: PublishedReferencePort) -> None:
        self._references = references
        self._spec = PublishableAgentSpec()

    async def validate_and_publish(self, agent: Agent) -> Result[None]:
        """Validate all domain invariants and set Agent to published state.

        Args:
            agent: Agent aggregate root instance.

        Returns:
            Result indicating success or PRECONDITION_FAILED Error.
        """
        if self._spec.is_satisfied_by(agent):
            references = await self.validate_references(agent)
            if references.is_failure:
                return references

        # An unsatisfied spec is reported by the aggregate itself, naming what is missing.
        return agent.publish()

    async def validate_references(self, agent: Agent) -> Result[None]:
        """Check that the Agent's Playbook and Prompt are published in its own workspace."""
        playbook_workspace = (
            await self._references.playbook_workspace(agent.playbook_id)
            if agent.playbook_id
            else None
        )
        prompt_workspace = (
            await self._references.prompt_workspace(agent.prompt_id) if agent.prompt_id else None
        )
        for name, workspace_id in (("Playbook", playbook_workspace), ("Prompt", prompt_workspace)):
            if workspace_id != agent.workspace_id:
                return Result.fail(
                    Error(
                        "PRECONDITION_FAILED",
                        f"A published Agent needs a published {name} from its own workspace",
                    )
                )
        return Result.ok(None)
