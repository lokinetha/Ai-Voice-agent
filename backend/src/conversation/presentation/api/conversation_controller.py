"""
Thin FastAPI Conversation Controller.

Translates HTTP requests into Commands/Queries, dispatches to handlers,
and translates Result outputs into HTTP responses. Zero business logic.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from shared.presentation.http import (
    AccessControl,
    Resource,
    get_access,
    get_read_access,
    http_error,
    inject,
    to_http_exception,
)

from conversation.application.commands.add_message import (
    AddMessageCommand,
    AddMessageHandler,
)
from conversation.application.commands.end_conversation import (
    EndConversationCommand,
    EndConversationHandler,
)
from conversation.application.commands.pause_conversation import (
    PauseConversationCommand,
    PauseConversationHandler,
)
from conversation.application.commands.resume_conversation import (
    ResumeConversationCommand,
    ResumeConversationHandler,
)
from conversation.application.commands.start_conversation import (
    StartConversationCommand,
    StartConversationHandler,
)
from conversation.application.commands.summarize_conversation import (
    SummarizeConversationCommand,
    SummarizeConversationHandler,
)
from conversation.application.dto.conversation_dto import (
    ConversationDTO,
    MessageDTO,
)
from conversation.application.queries.get_conversation import (
    GetConversationHandler,
    GetConversationQuery,
)
from conversation.application.queries.get_conversation_messages import (
    GetConversationMessagesHandler,
    GetConversationMessagesQuery,
)
from conversation.application.queries.list_conversations import (
    ListConversationsHandler,
    ListConversationsQuery,
)
from conversation.application.queries.search_conversation import (
    SearchConversationHandler,
    SearchConversationQuery,
)
from conversation.presentation.schemas.requests import (
    AddMessageRequest,
    EndConversationRequest,
    PauseConversationRequest,
    SearchConversationRequest,
    StartConversationRequest,
    SummarizeConversationRequest,
)
from conversation.presentation.schemas.responses import (
    ConversationMetricsResponse,
    ConversationResponse,
    ConversationSummaryResponse,
    MessageResponse,
    ParticipantResponse,
)

router = APIRouter(prefix="/conversations", tags=["Conversation Management"])


def _to_msg_response(dto: MessageDTO) -> MessageResponse:
    return MessageResponse(
        id=dto.id,
        participant_id=dto.participant_id,
        participant_role=dto.participant_role,
        content=dto.content,
        sequence_number=dto.sequence_number,
        metadata=dto.metadata,
        created_at=dto.created_at,
    )


def _to_conv_response(dto: ConversationDTO) -> ConversationResponse:
    metrics = None
    if dto.metrics is not None:
        metrics = ConversationMetricsResponse(
            duration_seconds=dto.metrics.duration_seconds,
            total_messages=dto.metrics.total_messages,
            agent_messages=dto.metrics.agent_messages,
            customer_messages=dto.metrics.customer_messages,
            turn_count=dto.metrics.turn_count,
        )

    summary = None
    if dto.summary is not None:
        summary = ConversationSummaryResponse(
            text=dto.summary.text,
            key_topics=list(dto.summary.key_topics),
            sentiment=dto.summary.sentiment,
            action_items=list(dto.summary.action_items),
        )

    participants = [
        ParticipantResponse(
            id=p.id,
            name=p.name,
            role=p.role,
            external_id=p.external_id,
            is_active=p.is_active,
            created_at=p.created_at,
        )
        for p in dto.participants
    ]

    messages = [_to_msg_response(m) for m in dto.messages]

    return ConversationResponse(
        id=dto.id,
        workspace_id=dto.workspace_id,
        agent_id=dto.agent_id,
        channel=dto.channel,
        language=dto.language,
        status=dto.status,
        message_count=dto.message_count,
        participant_count=dto.participant_count,
        version=dto.version,
        created_at=dto.created_at,
        metrics=metrics,
        summary=summary,
        participants=participants,
        messages=messages,
    )


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Start a new Conversation",
)
async def start_conversation(
    request: StartConversationRequest,
    handler: StartConversationHandler = Depends(inject(StartConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching StartConversationCommand."""
    await access.require_workspace(request.workspace_id)
    if await access.require(Resource.AGENT, request.agent_id) != request.workspace_id:
        raise http_error("NOT_FOUND", f"Agent '{request.agent_id}' not found")
    command = StartConversationCommand(
        workspace_id=request.workspace_id,
        agent_id=request.agent_id,
        channel=request.channel,
        participant_name=request.participant_name,
        customer_external_id=request.customer_external_id,
        language=request.language,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Conversation details",
)
async def get_conversation(
    conversation_id: str,
    handler: GetConversationHandler = Depends(inject(GetConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching GetConversationQuery."""
    await access.require(Resource.CONVERSATION, conversation_id)
    query = GetConversationQuery(conversation_id=conversation_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.post(
    "/{conversation_id}/messages",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add Message to Conversation",
)
async def add_message(
    conversation_id: str,
    request: AddMessageRequest,
    handler: AddMessageHandler = Depends(inject(AddMessageHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Append a message; ``messages`` in the response holds just the new message."""
    await access.require(Resource.CONVERSATION, conversation_id)
    command = AddMessageCommand(
        conversation_id=conversation_id,
        participant_id=request.participant_id,
        role=request.role,
        content=request.content,
        metadata=request.metadata,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.get(
    "/{conversation_id}/messages",
    response_model=list[MessageResponse],
    status_code=status.HTTP_200_OK,
    summary="Get Conversation Messages",
    description=(
        "Messages in order, one page at a time. If a full page is returned, request the next one "
        "with `after_sequence` set to the last message's `sequence_number`."
    ),
)
async def get_conversation_messages(
    conversation_id: str,
    after_sequence: int | None = Query(default=None, ge=0, le=2**31 - 1),
    limit: int = Query(default=100, ge=1, le=500),
    handler: GetConversationMessagesHandler = Depends(inject(GetConversationMessagesHandler)),
    access: AccessControl = Depends(get_access),
) -> list[MessageResponse]:
    """Endpoint dispatching GetConversationMessagesQuery."""
    await access.require(Resource.CONVERSATION, conversation_id)
    query = GetConversationMessagesQuery(
        conversation_id=conversation_id, after_sequence=after_sequence, limit=limit
    )
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_msg_response(m) for m in result.value]


@router.post(
    "/{conversation_id}/pause",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Pause Conversation",
)
async def pause_conversation(
    conversation_id: str,
    request: PauseConversationRequest = PauseConversationRequest(),
    handler: PauseConversationHandler = Depends(inject(PauseConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching PauseConversationCommand."""
    await access.require(Resource.CONVERSATION, conversation_id)
    command = PauseConversationCommand(
        conversation_id=conversation_id,
        reason=request.reason,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.post(
    "/{conversation_id}/resume",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Resume Conversation",
)
async def resume_conversation(
    conversation_id: str,
    handler: ResumeConversationHandler = Depends(inject(ResumeConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching ResumeConversationCommand."""
    await access.require(Resource.CONVERSATION, conversation_id)
    command = ResumeConversationCommand(conversation_id=conversation_id)
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.post(
    "/{conversation_id}/end",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="End Conversation",
)
async def end_conversation(
    conversation_id: str,
    request: EndConversationRequest = EndConversationRequest(),
    handler: EndConversationHandler = Depends(inject(EndConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching EndConversationCommand."""
    await access.require(Resource.CONVERSATION, conversation_id)
    command = EndConversationCommand(
        conversation_id=conversation_id,
        reason=request.reason,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.post(
    "/{conversation_id}/summarize",
    response_model=ConversationResponse,
    status_code=status.HTTP_200_OK,
    summary="Summarize Conversation",
)
async def summarize_conversation(
    conversation_id: str,
    request: SummarizeConversationRequest,
    handler: SummarizeConversationHandler = Depends(inject(SummarizeConversationHandler)),
    access: AccessControl = Depends(get_access),
) -> ConversationResponse:
    """Endpoint dispatching SummarizeConversationCommand."""
    await access.require(Resource.CONVERSATION, conversation_id)
    command = SummarizeConversationCommand(
        conversation_id=conversation_id,
        summary_text=request.summary_text,
        key_topics=tuple(request.key_topics),
        sentiment=request.sentiment,
        action_items=tuple(request.action_items),
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_conv_response(result.value)


@router.get(
    "",
    response_model=list[ConversationResponse],
    status_code=status.HTTP_200_OK,
    summary="List Conversations by Workspace, newest first",
)
async def list_conversations(
    workspace_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    handler: ListConversationsHandler = Depends(inject(ListConversationsHandler)),
    access: AccessControl = Depends(get_access),
) -> list[ConversationResponse]:
    """Endpoint dispatching ListConversationsQuery."""
    await access.require_workspace(workspace_id)
    query = ListConversationsQuery(workspace_id=workspace_id, limit=limit, offset=offset)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_conv_response(c) for c in result.value]


@router.post(
    "/search",
    response_model=list[ConversationResponse],
    status_code=status.HTTP_200_OK,
    summary="Search Conversations",
)
async def search_conversations(
    request: SearchConversationRequest,
    handler: SearchConversationHandler = Depends(inject(SearchConversationHandler)),
    access: AccessControl = Depends(get_read_access),
) -> list[ConversationResponse]:
    """Endpoint dispatching SearchConversationQuery."""
    if request.workspace_id is not None:
        workspace_id = await access.require_workspace(request.workspace_id)
        if request.agent_id:
            await access.require(Resource.AGENT, request.agent_id)
    elif request.agent_id:
        workspace_id = await access.require(Resource.AGENT, request.agent_id)
    else:
        raise http_error("VALIDATION_ERROR", "workspace_id or agent_id is required")

    query = SearchConversationQuery(
        workspace_id=workspace_id,
        agent_id=request.agent_id,
        status=request.status,
        limit=request.limit,
        offset=request.offset,
    )
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_conv_response(c) for c in result.value]
