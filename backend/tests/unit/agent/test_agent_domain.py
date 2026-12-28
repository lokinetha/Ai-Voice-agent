"""
Unit tests for Agent Domain Layer and Aggregate Invariants.
"""

from __future__ import annotations

import asyncio
import unittest

from agent.domain.events.agent_cloned import AgentCloned
from agent.domain.events.agent_created import AgentCreated
from agent.domain.events.agent_published import AgentPublished
from agent.domain.factories.agent_factory import AgentFactory
from agent.domain.ports.published_reference_port import PublishedReferencePort
from agent.domain.services.agent_publishing_service import AgentPublishingService
from agent.domain.value_objects.agent_status import AgentStatusType
from agent.domain.value_objects.agent_type import AgentType
from shared.kernel.result import Result
from shared.kernel.value_objects import PlaybookId, PromptId, WorkspaceId


class FakePublishedReferences(PublishedReferencePort):
    """Published playbooks and prompts by id, with the workspace that owns them."""

    def __init__(self, playbooks: dict[str, str], prompts: dict[str, str]) -> None:
        self.playbooks = playbooks
        self.prompts = prompts

    async def playbook_workspace(self, playbook_id: PlaybookId) -> WorkspaceId | None:
        owner = self.playbooks.get(str(playbook_id.value))
        return WorkspaceId(owner) if owner else None

    async def prompt_workspace(self, prompt_id: PromptId) -> WorkspaceId | None:
        owner = self.prompts.get(str(prompt_id.value))
        return WorkspaceId(owner) if owner else None


class TestAgentDomain(unittest.TestCase):
    def test_agent_factory_creation(self) -> None:
        ws_id = WorkspaceId("ws-agent-1")
        agent = AgentFactory.create(
            workspace_id=ws_id,
            name="Inbound Support Agent",
            agent_type=AgentType.support(),
        )

        self.assertEqual(agent.name, "Inbound Support Agent")
        self.assertEqual(agent.workspace_id, ws_id)
        self.assertEqual(agent.status.value, AgentStatusType.DRAFT)
        self.assertIsNone(agent.playbook_id)
        self.assertIsNone(agent.prompt_id)

        events = agent.domain_events
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], AgentCreated)

    def test_cannot_publish_without_playbook(self) -> None:
        agent = AgentFactory.create(
            workspace_id=WorkspaceId("ws-1"),
            name="Test Agent",
        )
        # Attempt to publish without playbook or prompt
        res = agent.publish()
        self.assertTrue(res.is_failure)
        self.assertEqual(res.error.code, "PRECONDITION_FAILED")
        self.assertIn("Playbook", res.error.message)

    def test_cannot_publish_without_prompt(self) -> None:
        agent = AgentFactory.create(
            workspace_id=WorkspaceId("ws-1"),
            name="Test Agent",
        )
        agent.set_playbook_id(PlaybookId("pb-100"))

        # Has playbook_id but missing prompt_id
        res = agent.publish()
        self.assertTrue(res.is_failure)
        self.assertEqual(res.error.code, "PRECONDITION_FAILED")
        self.assertIn("Prompt", res.error.message)

    def test_publish_success_when_invariants_satisfied(self) -> None:
        agent = AgentFactory.create(
            workspace_id=WorkspaceId("ws-1"),
            name="Publishable Agent",
        )
        agent.set_playbook_id(PlaybookId("pb-100"))
        agent.set_prompt_id(PromptId("pmt-200"))
        agent.clear_events()

        # Both Playbook and Prompt present -> publish succeeds
        res = agent.publish()
        self.assertTrue(res.is_success)
        self.assertEqual(agent.status.value, AgentStatusType.PUBLISHED)

        events = agent.domain_events
        self.assertEqual(len(events), 1)
        self.assertIsInstance(events[0], AgentPublished)

    def test_agent_cloning(self) -> None:
        agent = AgentFactory.create(
            workspace_id=WorkspaceId("ws-1"),
            name="Original Agent",
        )
        agent.set_playbook_id(PlaybookId("pb-1"))
        agent.set_prompt_id(PromptId("pmt-1"))

        clone_res = agent.clone(new_name="Cloned Agent Copy")
        self.assertTrue(clone_res.is_success)

        cloned = clone_res.value
        self.assertEqual(cloned.name, "Cloned Agent Copy")
        self.assertNotEqual(cloned.id, agent.id)
        self.assertEqual(cloned.status.value, AgentStatusType.DRAFT)
        self.assertEqual(cloned.playbook_id, agent.playbook_id)

        events = cloned.domain_events
        self.assertTrue(any(isinstance(e, AgentCloned) for e in events))

    def test_publishing_service_validation(self) -> None:
        svc = AgentPublishingService(
            FakePublishedReferences(
                playbooks={"p1": "w", "p-foreign": "other"},
                prompts={"pr1": "w", "pr-foreign": "other"},
            )
        )
        agent = AgentFactory.create(workspace_id=WorkspaceId("w"), name="Svc Test")

        def publish_with(playbook_id: str, prompt_id: str) -> Result[None]:
            agent.set_playbook_id(PlaybookId(playbook_id))
            agent.set_prompt_id(PromptId(prompt_id))
            return asyncio.run(svc.validate_and_publish(agent))

        self.assertTrue(asyncio.run(svc.validate_and_publish(agent)).is_failure)
        for playbook_id, prompt_id in (
            ("p-unpublished", "pr1"),
            ("p1", "pr-unpublished"),
            ("p-foreign", "pr1"),
            ("p1", "pr-foreign"),
        ):
            result = publish_with(playbook_id, prompt_id)
            self.assertTrue(result.is_failure, (playbook_id, prompt_id))
            self.assertEqual(result.error.code, "PRECONDITION_FAILED")
            self.assertFalse(agent.status.is_published)

        self.assertTrue(publish_with("p1", "pr1").is_success)
        self.assertTrue(agent.status.is_published)

    def test_every_change_advances_the_version(self) -> None:
        agent = AgentFactory.create(workspace_id=WorkspaceId("w"), name="Versioned")
        versions = [agent.version]
        agent.update_name("Renamed")
        versions.append(agent.version)
        agent.set_playbook_id(PlaybookId("p1"))
        versions.append(agent.version)
        agent.archive()
        versions.append(agent.version)
        self.assertEqual(versions, sorted(set(versions)))

    def test_archived_agent_cannot_be_edited(self) -> None:
        agent = AgentFactory.create(workspace_id=WorkspaceId("w"), name="Old")
        agent.archive()
        self.assertEqual(agent.ensure_editable().error.code, "INVALID_STATE")


if __name__ == "__main__":
    unittest.main()
