"""
Persistence tests for conversations against a real PostgreSQL database.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import pytest
from app.database import Database
from conversation.application.commands.add_message import AddMessageCommand
from conversation.application.commands.end_conversation import EndConversationCommand
from conversation.application.commands.start_conversation import StartConversationCommand
from conversation.application.dto.conversation_dto import ConversationDTO
from conversation.bootstrap.dependency_injection import ConversationContainer
from conversation.domain.entities.participant import Participant
from conversation.domain.value_objects.conversation_summary import ConversationSummary
from conversation.domain.value_objects.participant_role import ParticipantRole
from conversation.infrastructure.persistence.sqlalchemy_conversation_repository import (
    SqlAlchemyConversationRepository,
)
from shared.kernel.value_objects import ConversationId, EntityId
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from voice.domain.ports.conversation_port import ConversationPortError
from voice.infrastructure.adapters.conversation_adapter import ConversationAdapter


@asynccontextmanager
async def open_database(url: str) -> AsyncIterator[Database]:
    database = Database(url, pooled=False)
    try:
        yield database
    finally:
        await database.dispose()


async def start(session: AsyncSession) -> ConversationDTO:
    result = await ConversationContainer(session).get_start_conversation_handler().handle(
        StartConversationCommand(
            workspace_id=str(uuid.uuid4()),
            agent_id=str(uuid.uuid4()),
            channel="VOICE",
            participant_name="రవి",
            customer_external_id="crm-7",
            language="te-IN",
        )
    )
    return result.value


@pytest.fixture
def run(database_url: str) -> Callable[[Callable[[Database], Awaitable[None]]], None]:
    """Run an async scenario with its own engine."""

    def runner(scenario: Callable[[Database], Awaitable[None]]) -> None:
        async def main() -> None:
            async with open_database(database_url) as database:
                await scenario(database)

        asyncio.run(main())

    return runner


def test_round_trip_of_the_whole_aggregate(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session:
            started = await start(session)
            add = ConversationContainer(session).get_add_message_handler()
            for index, role in enumerate(("CUSTOMER", "AGENT", "CUSTOMER")):
                result = await add.handle(
                    AddMessageCommand(
                        conversation_id=started.id,
                        role=role,
                        content=f"సందేశం {index}",
                        metadata={"turn": index, "words": [{"w": "x", "p": 0.5}]},
                    )
                )
                assert result.is_success

        async with database.session() as session:
            repository = SqlAlchemyConversationRepository(session)
            conv = await repository.get_for_update(ConversationId(started.id))
            assert conv.messages == ()  # loading for a change does not read the transcript
            assert conv.message_count == 3
            conv.end("bye")
            conv.summarize(
                ConversationSummary("Refund agreed", ("refund", "ధర"), "positive", ("call back",))
            )
            await repository.save(conv)
            await session.commit()

        async with database.session() as session:
            conv = await SqlAlchemyConversationRepository(session).get_by_id(
                ConversationId(started.id)
            )
        assert [(m.sequence_number, m.role.value, m.content) for m in conv.messages] == [
            (0, "CUSTOMER", "సందేశం 0"),
            (1, "AGENT", "సందేశం 1"),
            (2, "CUSTOMER", "సందేశం 2"),
        ]
        assert conv.messages[1].metadata == {"turn": 1, "words": [{"w": "x", "p": 0.5}]}
        by_role = {str(p.role.value): p for p in conv.participants}
        assert by_role["CUSTOMER"].name == "రవి"
        assert by_role["CUSTOMER"].external_id == "crm-7"
        assert by_role["AGENT"].external_id == started.agent_id
        assert conv.messages[0].participant_id == by_role["CUSTOMER"].id
        assert conv.messages[1].participant_id == by_role["AGENT"].id
        assert conv.memory.context_window[-1] == {"role": "customer", "content": "సందేశం 2"}
        assert (conv.metrics.agent_messages, conv.metrics.customer_messages) == (1, 2)
        assert conv.metrics.duration_seconds > 0
        assert conv.status.is_ended
        assert conv.language.code == "te-IN"
        assert conv.version == 2
        assert conv.summary == ConversationSummary(
            "Refund agreed", ("refund", "ధర"), "positive", ("call back",)
        )

    run(scenario)


def test_participant_changes_are_saved(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session:
            started = await start(session)
            repository = SqlAlchemyConversationRepository(session)
            conv = await repository.get_for_update(ConversationId(started.id))
            supervisor = Participant(EntityId(), "Priya", ParticipantRole.supervisor(), "emp-1")
            conv.add_participant(supervisor)
            await repository.save(conv)
            await session.commit()

        async with database.session() as session:
            repository = SqlAlchemyConversationRepository(session)
            conv = await repository.get_for_update(ConversationId(started.id))
            assert conv.get_participant(supervisor.id).name == "Priya"
            conv.remove_participant(supervisor.id)
            await repository.save(conv)
            await session.commit()

        async with database.session() as session:
            conv = await SqlAlchemyConversationRepository(session).get_by_id(
                ConversationId(started.id)
            )
            assert {str(p.role.value) for p in conv.participants} == {"AGENT", "CUSTOMER"}

    run(scenario)


def test_concurrent_appends_get_unique_consecutive_numbers(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session:
            started = await start(session)

        async def append(index: int) -> str:
            async with database.session() as session:
                return await ConversationAdapter(session).append_message_to_conversation(
                    started.id, "CUSTOMER" if index % 2 else "AGENT", f"message {index}"
                )

        ids = await asyncio.gather(*(append(i) for i in range(25)))

        async with database.session() as session:
            conv = await SqlAlchemyConversationRepository(session).get_by_id(
                ConversationId(started.id)
            )
        assert [m.sequence_number for m in conv.messages] == list(range(25))
        assert {m.content for m in conv.messages} == {f"message {i}" for i in range(25)}
        assert {str(m.id) for m in conv.messages} == set(ids)
        assert conv.metrics.total_messages == 25
        assert (conv.metrics.agent_messages, conv.metrics.customer_messages) == (13, 12)

    run(scenario)


def test_saving_a_stale_copy_never_drops_a_message(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session:
            started = await start(session)
        async with database.session() as stale_session, database.session() as session:
            stale_repository = SqlAlchemyConversationRepository(stale_session)
            stale = await stale_repository.get_by_id(ConversationId(started.id))
            await ConversationAdapter(session).append_message_to_conversation(
                started.id, "CUSTOMER", "first"
            )
            from conversation.domain.entities.message import Message
            from shared.kernel.value_objects import MessageId

            customer = stale.find_participant_by_role(ParticipantRole.customer())
            stale.add_message(
                Message(MessageId(), customer.id, customer.role, "second", stale.message_count)
            )
            with pytest.raises(IntegrityError):
                await stale_repository.save(stale)

    run(scenario)


def test_appending_does_not_read_or_rewrite_earlier_messages(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session:
            started = await start(session)
            await session.execute(
                text(
                    "INSERT INTO conversation_messages (id, conversation_id, participant_id, role,"
                    " content, sequence_number, metadata, created_at)"
                    " SELECT gen_random_uuid()::text, :id, 'p', 'CUSTOMER', 'old', n, '{}', now()"
                    " FROM generate_series(0, 4999) n"
                ),
                {"id": started.id},
            )
            await session.execute(
                text("UPDATE conversations SET total_messages = 5000 WHERE id = :id"),
                {"id": started.id},
            )
            await session.commit()

        statements: list[str] = []
        event.listen(
            database.engine.sync_engine,
            "before_cursor_execute",
            lambda conn, cursor, statement, *_: statements.append(statement),
        )
        async with database.session() as session:
            await ConversationAdapter(session).append_message_to_conversation(
                started.id, "AGENT", "new"
            )
        touching_messages = [s for s in statements if "conversation_messages" in s]
        assert len(touching_messages) == 1
        assert touching_messages[0].startswith("INSERT")

        async with database.session() as session:
            page = await SqlAlchemyConversationRepository(session).list_messages(
                ConversationId(started.id), after_sequence=4998
            )
        assert [(m.sequence_number, m.content) for m in page] == [(4999, "old"), (5000, "new")]

    run(scenario)


def test_adapter_reports_failures_and_leaves_no_lock_behind(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session, database.session() as other:
            started = await start(session)
            adapter = ConversationAdapter(session)
            for conversation_id, role, code in (
                ("missing", "CUSTOMER", "NOT_FOUND"),
                (started.id, "SUPERVISOR", "INVARIANT_VIOLATION"),
            ):
                with pytest.raises(ConversationPortError) as failure:
                    await adapter.append_message_to_conversation(conversation_id, role, "hi")
                assert failure.value.code == code

            # `session` is still open, as in a live call; another request must not be blocked.
            end = ConversationContainer(other).get_end_conversation_handler()
            result = await asyncio.wait_for(
                end.handle(EndConversationCommand(conversation_id=started.id)), timeout=5
            )
            assert result.is_success

            with pytest.raises(ConversationPortError, match="ended"):
                await adapter.append_message_to_conversation(started.id, "CUSTOMER", "hi")

    run(scenario)


def test_reads_in_a_long_lived_session_see_other_sessions_changes(run):
    async def scenario(database: Database) -> None:
        async with database.session() as session, database.session() as other:
            started = await start(session)
            repository = SqlAlchemyConversationRepository(session)
            await repository.get_by_id(ConversationId(started.id))
            await session.commit()
            await ConversationAdapter(other).append_message_to_conversation(
                started.id, "CUSTOMER", "from elsewhere"
            )
            conv = await repository.get_by_id(ConversationId(started.id))
            assert [m.content for m in conv.messages] == ["from elsewhere"]

    run(scenario)
