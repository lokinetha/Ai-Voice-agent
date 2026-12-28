"""
Persistence tests for playbooks and their published versions on real PostgreSQL.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from app.database import Database
from playbook.application.commands.playbook_content import (
    ExampleInput,
    GoalInput,
    ObjectionInput,
    PlaybookContent,
    RuleInput,
    StageInput,
    TransitionInput,
)
from playbook.application.mappers.playbook_mapper import PlaybookMapper
from playbook.domain.entities.playbook import Playbook
from playbook.domain.entities.playbook_goal import PlaybookGoal
from playbook.domain.factories.playbook_factory import PlaybookFactory
from playbook.domain.value_objects.communication_style import (
    CommunicationStyle,
    FormalityLevel,
    PacingType,
    ToneType,
)
from playbook.domain.value_objects.persona import Persona
from playbook.domain.value_objects.success_criteria import SuccessCriteria
from playbook.infrastructure.persistence.sqlalchemy_playbook_repository import (
    SqlAlchemyPlaybookRepository,
)
from shared.kernel.value_objects import EntityId, WorkspaceId
from sqlalchemy.orm.exc import StaleDataError

CONTENT = PlaybookContent(
    goals=(GoalInput("Qualify", "Budget?", 2, False), GoalInput("Close", "", 1, True)),
    stages=(
        StageInput("Greeting", 1, "Say hello", (GoalInput("Build trust"), GoalInput("Get name"))),
        StageInput("Discovery", 2, "", (GoalInput("Find need", "Ask why", 3, False),)),
    ),
    transitions=(TransitionInput("Greeting", "Discovery", "customer replied"),),
    rules=(RuleInput("Zeta", "act z"), RuleInput("Alpha", "act a", "if a", False)),
    objections=(
        ObjectionInput("Too expensive", "Show value", "PRICE", "I understand."),
        ObjectionInput("Call later", "Agree on a time"),
    ),
    examples=(ExampleInput("Opening", "Hi", "Hello, how can I help?", "Friendly"),),
)


@pytest.fixture
def run(database_url: str) -> Callable[[Callable[[Database], Awaitable[None]]], None]:
    """Run an async scenario with its own engine."""

    def runner(scenario: Callable[[Database], Awaitable[None]]) -> None:
        async def main() -> None:
            database = Database(database_url, pooled=False)
            try:
                await scenario(database)
            finally:
                await database.dispose()

        asyncio.run(main())

    return runner


def full_playbook() -> Playbook:
    playbook = PlaybookFactory.create(
        workspace_id=WorkspaceId(),
        name="Sales",
        description="Everything filled in",
        persona=Persona("Asha", "Advisor", "Calm", "Insurance"),
        communication_style=CommunicationStyle(
            ToneType.EMPATHETIC, FormalityLevel.FORMAL, PacingType.SLOW, 4, True
        ),
        success_criteria=SuccessCriteria("conversion", 0.3, ("csat",), "Closed deals"),
    )
    assert CONTENT.apply_to(playbook).is_success
    return playbook


async def save(database: Database, playbook: Playbook) -> None:
    async with database.session() as session:
        await SqlAlchemyPlaybookRepository(session).save(playbook)
        await session.commit()


async def load(database: Database, playbook_id) -> Playbook:
    async with database.session() as session:
        return await SqlAlchemyPlaybookRepository(session).get_by_id(playbook_id)


def test_every_part_survives_insert_and_update(run):
    async def scenario(database: Database) -> None:
        playbook = full_playbook()
        await save(database, playbook)
        stored = await load(database, playbook.id)
        dto = PlaybookMapper.to_dto(stored)
        assert dto == PlaybookMapper.to_dto(playbook)
        assert [g.name for g in dto.stages[0].goals] == ["Build trust", "Get name"]
        assert [r.name for r in dto.rules] == ["Zeta", "Alpha"]

        stored.set_persona(Persona("Ravi", "Expert"))
        stored.add_goal(PlaybookGoal(id=EntityId(), name="Follow up"))
        changed = PlaybookContent(
            stages=(StageInput("Only stage", goals=(GoalInput("Only stage goal"),)),),
            rules=(),
            objections=(ObjectionInput("No time", "Be brief"),),
        )
        assert changed.apply_to(stored).is_success
        await save(database, stored)

        final = PlaybookMapper.to_dto(await load(database, playbook.id))
        assert final == PlaybookMapper.to_dto(stored)
        assert [g.name for g in final.goals] == ["Qualify", "Close", "Follow up"]
        assert [g.name for g in final.stages[0].goals] == ["Only stage goal"]
        assert (final.rules, final.transitions) == ((), ())
        assert [e.scenario for e in final.examples] == ["Opening"]

    run(scenario)


def test_published_versions_never_change(run):
    async def scenario(database: Database) -> None:
        playbook = full_playbook()
        await save(database, playbook)
        assert await latest(database, playbook) is None

        assert playbook.publish("first").is_success
        await save(database, playbook)
        first = PlaybookMapper.to_dto(playbook)
        first_number = first.version_info.version_number

        edited = await load(database, playbook.id)
        assert edited.status.is_published
        assert edited.update_metadata("Sales v2", "changed").is_success
        assert PlaybookContent(goals=(GoalInput("New goal"),)).apply_to(edited).is_success
        assert not edited.status.is_published
        await save(database, edited)
        # The draft edits are invisible to whoever uses the published version.
        assert PlaybookMapper.to_dto(await latest(database, playbook)) == first

        assert edited.publish("second").is_success
        await save(database, edited)
        second = PlaybookMapper.to_dto(await latest(database, playbook))
        assert second == PlaybookMapper.to_dto(edited)
        assert second.version_info.version_number == first_number + 1
        assert PlaybookMapper.to_dto(await version(database, playbook, first_number)) == first
        assert await version(database, playbook, first_number + 2) is None

        edited.archive()
        await save(database, edited)
        assert await latest(database, playbook) is None
        assert PlaybookMapper.to_dto(await version(database, playbook, first_number)) == first

    run(scenario)


def test_a_concurrent_change_is_not_overwritten(run):
    async def scenario(database: Database) -> None:
        playbook = full_playbook()
        await save(database, playbook)
        async with database.session() as mine, database.session() as theirs:
            my_repo = SqlAlchemyPlaybookRepository(mine)
            their_repo = SqlAlchemyPlaybookRepository(theirs)
            my_copy = await my_repo.get_by_id(playbook.id)
            their_copy = await their_repo.get_by_id(playbook.id)
            their_copy.set_persona(Persona("Theirs", "Role"))
            await their_repo.save(their_copy)
            await theirs.commit()
            my_copy.add_goal(PlaybookGoal(id=EntityId(), name="Mine"))
            with pytest.raises(StaleDataError):
                await my_repo.save(my_copy)
        assert (await load(database, playbook.id)).persona.name == "Theirs"

    run(scenario)


async def latest(database: Database, playbook: Playbook) -> Playbook | None:
    async with database.session() as session:
        return await SqlAlchemyPlaybookRepository(session).find_latest_published(playbook.id)


async def version(database: Database, playbook: Playbook, number: int) -> Playbook | None:
    async with database.session() as session:
        return await SqlAlchemyPlaybookRepository(session).find_published_version(
            playbook.id, number
        )
