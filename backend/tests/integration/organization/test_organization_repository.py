"""
Integration tests for SqlAlchemyOrganizationRepository on a real PostgreSQL schema.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from app.database import Database
from organization.application.commands.create_workspace import CreateWorkspaceCommand
from organization.bootstrap.dependency_injection import OrganizationContainer
from organization.domain.entities.organization import Organization
from organization.domain.factories.organization_factory import OrganizationFactory
from organization.domain.value_objects.org_settings import OrgSettings
from organization.domain.value_objects.plan import Plan
from organization.infrastructure.persistence.sqlalchemy_organization_repository import (
    SqlAlchemyOrganizationRepository,
)
from shared.kernel.value_objects import Email, Language, Region


def new_organization(plan: Plan | None = None) -> Organization:
    return OrganizationFactory.create("Acme", Email("billing@acme.com"), plan=plan)


def run(database_url: str, scenario: Callable[[Database], Awaitable[None]]) -> None:
    async def main() -> None:
        database = Database(database_url, pooled=False)
        try:
            await scenario(database)
        finally:
            await database.dispose()

    asyncio.run(main())


async def save(database: Database, organization: Organization) -> None:
    async with database.session() as session:
        await SqlAlchemyOrganizationRepository(session).save(organization)
        await session.commit()


async def load(database: Database, organization: Organization) -> Organization | None:
    async with database.session() as session:
        repository = SqlAlchemyOrganizationRepository(session)
        return await repository.get_by_tenant(organization.tenant_id)


def state(organization: Organization) -> tuple[object, ...]:
    return (
        organization.id, organization.tenant_id, organization.name, organization.plan,
        organization.billing_info, organization.settings, organization.created_at,
        [(w.id, w.name, w.status, w.created_at) for w in organization.workspaces],
    )


def test_round_trip_with_children_updates_and_delete(database_url: str) -> None:
    async def scenario(database: Database) -> None:
        organization = new_organization()
        await save(database, organization)
        loaded = await load(database, organization)
        assert loaded is not None and state(loaded) == state(organization)

        loaded.change_plan(Plan.pro())
        for name in ("Second", "Third"):
            assert loaded.create_workspace(name).is_success
        loaded.workspaces[0].deactivate()
        loaded.update_settings(OrgSettings(Language("te-IN"), Region("ap-south-1"), True, 30))
        await save(database, loaded)
        again = await load(database, organization)
        assert again is not None and state(again) == state(loaded)
        assert [w.name for w in again.workspaces] == ["Default Workspace", "Second", "Third"]

        async with database.session() as session:
            repository = SqlAlchemyOrganizationRepository(session)
            third = again.workspaces[2].id
            assert await repository.get_by_workspace_id(third) == organization
            assert await repository.get_by_id(organization.id) == organization
            await repository.delete(again)
            await session.commit()
            assert await repository.get_by_workspace_id(third) is None
        assert await load(database, organization) is None

    run(database_url, scenario)


def test_concurrent_workspace_creation_cannot_exceed_the_plan(database_url: str) -> None:
    async def scenario(database: Database) -> None:
        organization = new_organization(Plan.pro())  # 5 workspaces, 1 used
        await save(database, organization)

        async def create(n: int) -> bool:
            async with database.session() as session:
                handler = OrganizationContainer(session).get_create_workspace_handler()
                result = await handler.handle(
                    CreateWorkspaceCommand(organization.tenant_id.value, f"Workspace {n}")
                )
                return result.is_success

        created = await asyncio.gather(*(create(n) for n in range(10)))
        assert created.count(True) == 4
        loaded = await load(database, organization)
        assert loaded is not None and len(loaded.workspaces) == 5

    run(database_url, scenario)
