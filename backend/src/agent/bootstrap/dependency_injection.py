"""
Agent Bounded Context Dependency Injection Bootstrap.
"""

from __future__ import annotations

from identity.bootstrap.dependency_injection import SqlAlchemyUnitOfWork
from playbook.infrastructure.persistence.sqlalchemy_playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from prompt.infrastructure.persistence.sqlalchemy_prompt_repository import (
    SqlAlchemyPromptRepository,
)
from shared.config.settings import Settings
from shared.config.settings import settings as default_settings
from shared.kernel.unit_of_work import UnitOfWork
from sqlalchemy.ext.asyncio import AsyncSession

from agent.application.agent_defaults import AgentDefaults
from agent.application.commands.archive_agent import ArchiveAgentHandler
from agent.application.commands.clone_agent import CloneAgentHandler
from agent.application.commands.create_agent import CreateAgentHandler
from agent.application.commands.publish_agent import PublishAgentHandler
from agent.application.commands.update_agent import UpdateAgentHandler
from agent.application.queries.get_agent import GetAgentHandler
from agent.application.queries.list_agents import ListAgentsHandler
from agent.domain.repositories.agent_repository import AgentRepository
from agent.domain.services.agent_publishing_service import AgentPublishingService
from agent.infrastructure.adapters.published_reference_adapter import (
    PublishedReferenceAdapter,
)
from agent.infrastructure.adapters.sql_agent_quota_adapter import SqlAgentQuotaAdapter
from agent.infrastructure.persistence.sqlalchemy_agent_repository import (
    SqlAlchemyAgentRepository,
)


class AgentContainer:
    """Dependency Container for Agent Context services and handlers."""

    def __init__(
        self,
        session: AsyncSession,
        unit_of_work: UnitOfWork | None = None,
        settings: Settings = default_settings,
    ) -> None:
        self._session = session
        self._agent_repository: AgentRepository = SqlAlchemyAgentRepository(session)
        self._publishing_service = AgentPublishingService(
            PublishedReferenceAdapter(
                SqlAlchemyPlaybookRepository(session), SqlAlchemyPromptRepository(session)
            )
        )
        self._quota = SqlAgentQuotaAdapter(session)
        self._defaults = AgentDefaults.from_settings(settings)
        self._uow: UnitOfWork = unit_of_work or SqlAlchemyUnitOfWork(session)

    @property
    def agent_repository(self) -> AgentRepository:
        return self._agent_repository

    @property
    def publishing_service(self) -> AgentPublishingService:
        return self._publishing_service

    @property
    def unit_of_work(self) -> UnitOfWork:
        return self._uow

    def get_create_agent_handler(self) -> CreateAgentHandler:
        return CreateAgentHandler(
            agent_repository=self._agent_repository,
            quota=self._quota,
            defaults=self._defaults,
            unit_of_work=self._uow,
        )

    def get_update_agent_handler(self) -> UpdateAgentHandler:
        return UpdateAgentHandler(
            agent_repository=self._agent_repository,
            publishing_service=self._publishing_service,
            defaults=self._defaults,
            unit_of_work=self._uow,
        )

    def get_publish_agent_handler(self) -> PublishAgentHandler:
        return PublishAgentHandler(
            agent_repository=self._agent_repository,
            publishing_service=self._publishing_service,
            unit_of_work=self._uow,
        )

    def get_archive_agent_handler(self) -> ArchiveAgentHandler:
        return ArchiveAgentHandler(
            agent_repository=self._agent_repository,
            unit_of_work=self._uow,
        )

    def get_clone_agent_handler(self) -> CloneAgentHandler:
        return CloneAgentHandler(
            agent_repository=self._agent_repository,
            quota=self._quota,
            unit_of_work=self._uow,
        )

    def get_agent_handler(self) -> GetAgentHandler:
        return GetAgentHandler(
            agent_repository=self._agent_repository,
        )

    def get_list_agents_handler(self) -> ListAgentsHandler:
        return ListAgentsHandler(
            agent_repository=self._agent_repository,
        )
