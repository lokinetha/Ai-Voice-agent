"""
SQLAlchemy 2.x Repository Implementation for Conversation Aggregate Root.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from shared.kernel.specification import Specification
from shared.kernel.value_objects import (
    AgentId,
    ConversationId,
    EntityId,
    MessageId,
    Timestamp,
    WorkspaceId,
)
from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from conversation.domain.entities.conversation import Conversation
from conversation.domain.entities.conversation_memory import ConversationMemory
from conversation.domain.entities.conversation_timeline import (
    ConversationTimeline,
)
from conversation.domain.entities.message import Message
from conversation.domain.entities.participant import Participant
from conversation.domain.events.message_added import MessageAdded
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)
from conversation.domain.value_objects.conversation_channel import (
    ChannelType,
    ConversationChannel,
)
from conversation.domain.value_objects.conversation_language import (
    ConversationLanguage,
)
from conversation.domain.value_objects.conversation_metrics import (
    ConversationMetrics,
)
from conversation.domain.value_objects.conversation_status import (
    ConversationStatus,
    ConversationStatusType,
)
from conversation.domain.value_objects.conversation_summary import (
    ConversationSummary,
)
from conversation.domain.value_objects.participant_role import (
    ParticipantRole,
    RoleCategory,
)
from conversation.infrastructure.persistence.models import (
    ConversationModel,
    MessageModel,
    ParticipantModel,
)


class SqlAlchemyConversationRepository(ConversationRepository):
    """SQLAlchemy implementation of ConversationRepository."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, id: ConversationId) -> Conversation | None:
        """Retrieve Conversation aggregate by ID, including all messages."""
        model = await self._session.scalar(
            select(ConversationModel)
            .where(ConversationModel.id == str(id.value))
            .options(selectinload(ConversationModel.messages))
            .execution_options(populate_existing=True)
        )
        return None if model is None else self._to_aggregate(model, model.messages)

    async def get_for_update(self, id: ConversationId) -> Conversation | None:
        """Lock the conversation's row and load everything but its messages."""
        model = await self._session.scalar(
            select(ConversationModel)
            .where(ConversationModel.id == str(id.value))
            .with_for_update()
            # The session may already hold this row as it was before we got the lock.
            .execution_options(populate_existing=True)
        )
        return None if model is None else self._to_aggregate(model)

    async def list_messages(
        self, id: ConversationId, after_sequence: int | None = None, limit: int = 100
    ) -> list[Message]:
        """Page through a Conversation's messages in ascending sequence order."""
        stmt = select(MessageModel).where(MessageModel.conversation_id == str(id.value))
        if after_sequence is not None:
            stmt = stmt.where(MessageModel.sequence_number > after_sequence)
        models = await self._session.scalars(
            stmt.order_by(MessageModel.sequence_number).limit(limit)
        )
        return [self._to_message(m) for m in models]

    async def search(
        self,
        workspace_id: WorkspaceId,
        agent_id: AgentId | None = None,
        status: ConversationStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Conversation]:
        """Find a Workspace's Conversations, newest first."""
        stmt = select(ConversationModel).where(
            ConversationModel.workspace_id == str(workspace_id.value)
        )
        if agent_id is not None:
            stmt = stmt.where(ConversationModel.agent_id == str(agent_id.value))
        if status is not None:
            stmt = stmt.where(ConversationModel.status == status.value.value)
        models = await self._session.scalars(
            stmt.order_by(ConversationModel.created_at.desc(), ConversationModel.id)
            .limit(limit)
            .offset(offset)
            .execution_options(populate_existing=True)
        )
        return [self._to_aggregate(m) for m in models]

    async def save(self, aggregate: Conversation) -> None:
        """Persist the conversation and the messages added to it since it was loaded."""
        conversation_id = str(aggregate.id.value)
        model = await self._session.get(ConversationModel, conversation_id)
        if model is None:
            model = ConversationModel(
                id=conversation_id,
                workspace_id=str(aggregate.workspace_id.value),
                agent_id=str(aggregate.agent_id.value),
                channel=aggregate.channel.value.value,
                language=aggregate.language.code,
                created_at=aggregate.created_at.value,
                participants=[],
            )
            self._session.add(model)
            new_messages = list(aggregate.messages)
        else:
            added = {e.message_id for e in aggregate.domain_events if isinstance(e, MessageAdded)}
            new_messages = [m for m in aggregate.messages if str(m.id.value) in added]

        model.status = aggregate.status.value.value
        model.duration_seconds = aggregate.metrics.duration_seconds
        model.total_messages = aggregate.metrics.total_messages
        model.agent_messages = aggregate.metrics.agent_messages
        model.customer_messages = aggregate.metrics.customer_messages
        model.turn_count = aggregate.metrics.turn_count
        model.version = aggregate.version
        if aggregate.summary is not None:
            model.summary_text = aggregate.summary.text
            model.summary_topics = list(aggregate.summary.key_topics)
            model.summary_sentiment = aggregate.summary.sentiment
            model.summary_actions = list(aggregate.summary.action_items)

        stored = {p.id: p for p in model.participants}
        model.participants = [
            self._apply_participant(stored.get(str(p.id.value)), p) for p in aggregate.participants
        ]
        await self._session.flush()

        if new_messages:
            await self._session.execute(
                # Saving the same aggregate twice is harmless; a sequence number taken by
                # another message still fails.
                insert(MessageModel).on_conflict_do_nothing(index_elements=[MessageModel.id]),
                [self._message_row(conversation_id, m) for m in new_messages],
            )

    async def delete(self, aggregate: Conversation) -> None:
        """Delete Conversation aggregate from persistence."""
        stmt = sql_delete(ConversationModel).where(
            ConversationModel.id == str(aggregate.id.value)
        )
        await self._session.execute(stmt)

    async def find(self, spec: Specification[Conversation]) -> list[Conversation]:
        """Find Conversation aggregates satisfying specification filter."""
        models = await self._session.scalars(
            select(ConversationModel)
            .options(selectinload(ConversationModel.messages))
            .execution_options(populate_existing=True)
        )
        aggregates = [self._to_aggregate(m, m.messages) for m in models]
        return [a for a in aggregates if spec.is_satisfied_by(a)]

    async def count(self, spec: Specification[Conversation]) -> int:
        """Count Conversation aggregates satisfying specification filter."""
        return len(await self.find(spec))

    @staticmethod
    def _apply_participant(
        model: ParticipantModel | None, participant: Participant
    ) -> ParticipantModel:
        """Update the participant's row, or create it."""
        if model is None:
            model = ParticipantModel(
                id=str(participant.id.value),
                external_id=participant.external_id,
                role=participant.role.value.value,
                created_at=participant.created_at.value,
            )
        model.name = participant.name
        model.is_active = participant.is_active
        return model

    @staticmethod
    def _message_row(conversation_id: str, message: Message) -> dict[str, Any]:
        return {
            "id": str(message.id.value),
            "conversation_id": conversation_id,
            "participant_id": str(message.participant_id.value),
            "role": message.role.value.value,
            "content": message.content,
            "sequence_number": message.sequence_number,
            "metadata_json": message.metadata,
            "created_at": message.created_at.value,
        }

    @staticmethod
    def _to_timestamp(value: datetime) -> Timestamp:
        return Timestamp(value if value.tzinfo else value.replace(tzinfo=UTC))

    @classmethod
    def _to_message(cls, model: MessageModel) -> Message:
        return Message(
            id=MessageId(model.id),
            participant_id=EntityId(model.participant_id),
            role=ParticipantRole(RoleCategory(model.role)),
            content=model.content,
            sequence_number=model.sequence_number,
            metadata=model.metadata_json,
            created_at=cls._to_timestamp(model.created_at),
        )

    @classmethod
    def _to_aggregate(
        cls, model: ConversationModel, message_models: Sequence[MessageModel] = ()
    ) -> Conversation:
        """Map ORM ConversationModel to domain Conversation aggregate root.

        The timeline is not stored; memory is derived from the messages that were loaded.
        """
        messages = [cls._to_message(m) for m in message_models]

        summary = None
        if model.summary_text is not None:
            summary = ConversationSummary(
                text=model.summary_text,
                key_topics=tuple(model.summary_topics or ()),
                sentiment=model.summary_sentiment or "neutral",
                action_items=tuple(model.summary_actions or ()),
            )

        return Conversation(
            id=ConversationId(model.id),
            workspace_id=WorkspaceId(model.workspace_id),
            agent_id=AgentId(model.agent_id),
            channel=ConversationChannel(ChannelType(model.channel)),
            language=ConversationLanguage(code=model.language),
            status=ConversationStatus(ConversationStatusType(model.status)),
            summary=summary,
            metrics=ConversationMetrics(
                duration_seconds=model.duration_seconds,
                total_messages=model.total_messages,
                agent_messages=model.agent_messages,
                customer_messages=model.customer_messages,
                turn_count=model.turn_count,
            ),
            participants=[
                Participant(
                    id=EntityId(p.id),
                    name=p.name,
                    role=ParticipantRole(RoleCategory(p.role)),
                    external_id=p.external_id,
                    is_active=p.is_active,
                    created_at=cls._to_timestamp(p.created_at),
                )
                for p in model.participants
            ],
            messages=messages,
            memory=ConversationMemory(
                id=EntityId(),
                context_window=[
                    {"role": m.role.value.value.lower(), "content": m.content}
                    for m in messages[-ConversationMemory.MAX_CONTEXT_ENTRIES :]
                ],
            ),
            timeline=ConversationTimeline(id=EntityId()),
            created_at=cls._to_timestamp(model.created_at),
            version=model.version,
        )
