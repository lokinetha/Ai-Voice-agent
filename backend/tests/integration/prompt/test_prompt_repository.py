"""
Persistence tests for prompts and their published versions on real PostgreSQL.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from app.database import Database
from prompt.application.mappers.prompt_mapper import PromptMapper
from prompt.domain.entities.prompt import Prompt
from prompt.domain.entities.prompt_constraint import PromptConstraint
from prompt.domain.entities.prompt_example import PromptExample
from prompt.domain.entities.prompt_instruction import PromptInstruction
from prompt.domain.ports.playbook_port import PlaybookDataDTO, PlaybookGoalData
from prompt.domain.services.prompt_compilation_service import PromptCompilationService
from prompt.domain.value_objects.prompt_template import PromptTemplate
from prompt.domain.value_objects.prompt_variable import PromptVariable
from prompt.infrastructure.persistence.sqlalchemy_prompt_repository import (
    SqlAlchemyPromptRepository,
)
from shared.kernel.value_objects import EntityId, PromptId, WorkspaceId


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


def compile_into(prompt: Prompt, playbook_name: str) -> None:
    data = PlaybookDataDTO(
        playbook_id="pb-1",
        version_number=2,
        name=playbook_name,
        description="",
        status="PUBLISHED",
        persona_name="Asha",
        persona_role="Advisor",
        persona_description="",
        tone="FRIENDLY",
        formality="FORMAL",
        pacing="FAST",
        goals=(PlaybookGoalData("Help", "Solve it", 1, True),),
    )
    text, sections, metadata = PromptCompilationService().compile(data).value
    assert prompt.set_compilation_result(text, sections, metadata).is_success


async def save(database: Database, prompt: Prompt) -> None:
    async with database.session() as session:
        await SqlAlchemyPromptRepository(session).save(prompt)
        await session.commit()


async def load(database: Database, prompt_id: PromptId) -> Prompt:
    async with database.session() as session:
        return await SqlAlchemyPromptRepository(session).get_by_id(prompt_id)


def test_every_part_survives_insert_and_update(run):
    async def scenario(database: Database) -> None:
        prompt = Prompt(
            id=PromptId(),
            workspace_id=WorkspaceId(),
            name="Parts",
            template=PromptTemplate("CUSTOM", ("GOALS", "PERSONA"), "Start", "End"),
            instructions=[
                PromptInstruction(EntityId(), "Listen first", 1, True),
                PromptInstruction(EntityId(), "Offer help", 2, False),
            ],
            variables=[PromptVariable("city", "Hyderabad", "Where")],
            constraints=[
                PromptConstraint(EntityId(), "SAFETY", "No legal advice"),
                PromptConstraint(EntityId(), "BRAND", "Say the company name"),
            ],
            examples=[PromptExample(EntityId(), "Hi", "Hello!", "opening")],
        )
        await save(database, prompt)
        stored = await load(database, prompt.id)
        assert PromptMapper.to_dto(stored) == PromptMapper.to_dto(prompt)
        assert stored.template == prompt.template
        assert stored.variables == prompt.variables
        assert [i.text for i in stored.instructions] == ["Listen first", "Offer help"]
        assert [c.rule_text for c in stored.constraints] == [
            "No legal advice",
            "Say the company name",
        ]

        # Compiling happens on a stored prompt: the sections must reach the database too.
        compile_into(stored, "Compiled")
        await save(database, stored)
        final = await load(database, prompt.id)
        assert PromptMapper.to_dto(final) == PromptMapper.to_dto(stored)
        assert [s.title for s in final.sections] == [
            "1. Persona & Tone",
            "2. Strategic Goals",
            "3. Speaking Rules",
        ]
        assert [i.text for i in final.sections[1].instructions] == [
            "[MANDATORY] Priority 1: Help - Solve it"
        ]
        assert final.compilation_metadata == stored.compilation_metadata

    run(scenario)


def test_recompiling_keeps_the_published_version_available(run):
    async def scenario(database: Database) -> None:
        prompt = Prompt(id=PromptId(), workspace_id=WorkspaceId(), name="Live")
        compile_into(prompt, "First")
        prompt.publish("v1")
        await save(database, prompt)
        first = PromptMapper.to_dto(prompt)

        prompt = await load(database, prompt.id)
        compile_into(prompt, "Second")
        await save(database, prompt)
        async with database.session() as session:
            repository = SqlAlchemyPromptRepository(session)
            latest = await repository.find_latest_published(prompt.id)
            assert PromptMapper.to_dto(latest) == first
            assert "Second" in (await repository.get_by_id(prompt.id)).compiled_prompt_text

        prompt.publish("v2")
        await save(database, prompt)
        prompt.archive()
        await save(database, prompt)
        async with database.session() as session:
            repository = SqlAlchemyPromptRepository(session)
            assert await repository.find_latest_published(prompt.id) is None
            old = await repository.find_published_version(prompt.id, 2)
            new = await repository.find_published_version(prompt.id, 3)
        assert PromptMapper.to_dto(old) == first
        assert "Playbook: Second" in new.compiled_prompt_text

    run(scenario)
