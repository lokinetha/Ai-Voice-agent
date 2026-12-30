"""
Live voice API: complete voice turns over HTTP and conversations over a WebSocket.

Speaks the wire protocol only; the conversation itself runs in ``LiveVoiceService``.

WebSocket protocol, client to server:

- ``start`` {token, agent_id, language, conversation_id} must come first. ``language`` is
  'auto' or a supported locale; a ``conversation_id`` continues an earlier conversation.
- Binary frames carry speech as PCM s16le, mono, 16 kHz; ``end_of_utterance`` completes it.
- ``text`` {text} is a typed utterance.
- ``interrupt`` {discard} silences the agent, as does speaking or typing. Speech that was not
  transcribed yet is joined to what is said next, unless ``discard`` (default false) is true.
- ``stop`` hangs up.

Server to client:

- ``ready`` {session_id, conversation_id, agent}.
- ``transcript`` {turn, text, language, stt_ms}: what the customer said or typed.
- ``agent_text`` {turn, delta} while the answer is generated.
- ``audio`` {turn, seq, text}, followed by one binary frame: a WAV file with that sentence.
- Every turn ends with exactly one of ``turn_end`` {turn, text, metrics}, once the answer has
  had time to be played; ``interrupted`` {turn}; ``no_speech``; or ``error``. If only the
  speech synthesis failed, ``turn_end`` is followed by an ``error``.
- ``error`` {code, message, fatal}: the connection closes after a fatal one. After the fatal
  ``REPLACED`` a client must not reconnect by itself: the conversation goes on in a newer
  connection, which it would replace in turn.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import ValidationError
from shared.presentation.http import (
    AccessControl,
    Resource,
    get_access,
    http_error,
    to_http_exception,
)

from voice.application.commands.execute_voice_turn import ExecuteVoiceTurnCommand
from voice.application.ports.live_client_port import ClientGone
from voice.application.ports.live_store_port import LiveVoiceError
from voice.application.services.live_voice_service import (
    MAX_UTTERANCE_SECONDS,
    LiveConversation,
    LiveVoiceService,
    replaced_error,
)
from voice.bootstrap.dependency_injection import VoiceContainer
from voice.infrastructure.adapters.live_store_adapter import LiveStoreAdapter
from voice.presentation.api.dependencies import (
    create_voice_container,
    get_voice_container,
)
from voice.presentation.api.websocket_client import WebSocketClient
from voice.presentation.schemas.live import (
    ID_PATTERN,
    LiveInterruptMessage,
    LiveMessage,
    LiveStartMessage,
    LiveTextMessage,
    LiveTurnMetricsResponse,
    LiveTurnResponse,
    parse_live_message,
)

logger = logging.getLogger(__name__)

START_TIMEOUT_SECONDS = 10
IDLE_TIMEOUT_SECONDS = 300
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

_POLICY_VIOLATION = 1008
_INTERNAL_ERROR = 1011

router = APIRouter(prefix="/voice", tags=["Live Voice"])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the service shared by all live sessions, which counts and limits them."""
    runtime = app.state.runtime
    store = LiveStoreAdapter(
        open_database=app.state.database.session,
        create_container=lambda session: create_voice_container(app, session),
        stt_provider_name=runtime.settings.stt_provider,
        tts_provider_name=runtime.settings.tts_provider,
    )
    app.state.live_voice = LiveVoiceService(store, runtime.stt, runtime.tts)
    yield


@router.post("/turn", response_model=LiveTurnResponse, summary="Say something to an agent")
async def execute_voice_turn(
    agent_id: str = Form(pattern=ID_PATTERN),
    audio: UploadFile = File(description="Speech in any browser format, WAV, MP3, M4A or Ogg"),
    language: str = Form(default="auto", max_length=20),
    conversation_id: str | None = Form(default=None, pattern=ID_PATTERN),
    container: VoiceContainer = Depends(get_voice_container),
    access: AccessControl = Depends(get_access),
) -> LiveTurnResponse:
    """Endpoint dispatching ExecuteVoiceTurnCommand."""
    workspace_id = await access.require(Resource.AGENT, agent_id)
    if conversation_id is not None:
        await access.require(Resource.CONVERSATION, conversation_id)
    if (audio.size or 0) > MAX_UPLOAD_BYTES:
        raise http_error(
            "PAYLOAD_TOO_LARGE", f"The audio may have at most {MAX_UPLOAD_BYTES // 2**20} MB"
        )

    result = await container.get_execute_voice_turn_handler().handle(
        ExecuteVoiceTurnCommand(
            workspace_id=workspace_id,
            agent_id=agent_id,
            conversation_id=conversation_id or "",
            audio_bytes=await audio.read(),
            language=language,
            max_audio_seconds=MAX_UTTERANCE_SECONDS,
        )
    )
    if result.is_failure:
        raise to_http_exception(result.error)
    turn = result.value
    return LiveTurnResponse(
        conversation_id=turn.conversation_id,
        transcript=turn.transcript,
        language=turn.detected_language,
        response_text=turn.agent_response_text,
        audio_base64=base64.b64encode(turn.audio_bytes).decode(),
        metrics=LiveTurnMetricsResponse(
            stt_ms=turn.stt_latency_ms,
            llm_ms=turn.llm_latency_ms,
            tts_ms=turn.tts_latency_ms,
            total_ms=turn.total_latency_ms,
        ),
    )


@router.websocket("/live")
async def live_voice(websocket: WebSocket) -> None:
    """Hold a spoken conversation; the module docstring describes the protocol."""
    await websocket.accept()
    client = WebSocketClient(websocket)
    close_code = 1000
    try:
        start = await _receive_start(websocket)
        tenant_id = await _authorize(websocket, start)
        async with websocket.app.state.live_voice.session(
            client, tenant_id, start.agent_id, start.conversation_id, start.language
        ) as conversation:
            await client.send_event(
                {
                    "type": "ready",
                    "session_id": conversation.session_id,
                    "conversation_id": conversation.conversation_id,
                    "agent": {"id": conversation.agent.id, "name": conversation.agent.name},
                }
            )
            await _unless_replaced(conversation, _converse(websocket, client, conversation))
    except ClientGone:
        return
    except LiveVoiceError as err:
        close_code = _POLICY_VIOLATION
        await _send_fatal(client, err.code, err.message)
    except Exception:
        logger.exception("Live voice connection failed")
        close_code = _INTERNAL_ERROR
        await _send_fatal(client, "INTERNAL_ERROR", "Something went wrong on our side")
    try:
        await websocket.close(close_code)
    except (RuntimeError, WebSocketDisconnect):
        pass  # the client closed first


async def _receive_start(websocket: WebSocket) -> LiveStartMessage:
    try:
        async with asyncio.timeout(START_TIMEOUT_SECONDS):
            message = _parse(await _receive(websocket))
    except TimeoutError:
        raise LiveVoiceError("TIMEOUT", "No start message was received") from None
    if not isinstance(message, LiveStartMessage):
        raise LiveVoiceError("INVALID_MESSAGE", "The first message must be a valid 'start'")
    return message


async def _authorize(websocket: WebSocket, start: LiveStartMessage) -> str:
    """Check the token and everything it wants to use; returns the tenant."""
    state = websocket.app.state
    async with state.database.session() as session:
        user = await state.authenticate(start.token, session)
        if user is None:
            raise LiveVoiceError("UNAUTHORIZED", "Missing, invalid or expired access token")
        if user.is_read_only:
            raise LiveVoiceError("FORBIDDEN", "Your role does not allow live conversations")
        access = state.access_control(user, session)
        try:
            await access.require(Resource.AGENT, start.agent_id)
            if start.conversation_id is not None:
                await access.require(Resource.CONVERSATION, start.conversation_id)
        except HTTPException as exc:
            raise LiveVoiceError(exc.detail["code"], exc.detail["message"]) from exc
    return user.tenant_id


async def _unless_replaced(
    conversation: LiveConversation, talk: Coroutine[Any, Any, None]
) -> None:
    """Run ``talk``, but stop as soon as another connection continues the conversation."""
    talking = asyncio.create_task(talk)
    replaced = asyncio.create_task(conversation.replaced.wait())
    try:
        await asyncio.wait([talking, replaced], return_when=asyncio.FIRST_COMPLETED)
        if conversation.replaced.is_set():
            raise replaced_error()
        talking.result()
    finally:
        talking.cancel()
        replaced.cancel()
        await asyncio.gather(talking, replaced, return_exceptions=True)


async def _converse(
    websocket: WebSocket, client: WebSocketClient, conversation: LiveConversation
) -> None:
    """Pass on what the client sends until it stops."""
    while True:
        try:
            async with asyncio.timeout(IDLE_TIMEOUT_SECONDS):
                received = await _receive(websocket)
        except TimeoutError:
            if conversation.is_busy:
                continue
            raise LiveVoiceError(
                "IDLE_TIMEOUT", "The conversation was closed because nothing was said"
            ) from None

        if isinstance(received, bytes):
            await conversation.add_audio(received)
            continue
        message = _parse(received)
        if isinstance(message, LiveTextMessage):
            await conversation.add_text(message.text)
        elif message is None or isinstance(message, LiveStartMessage):
            await client.send_event(
                {
                    "type": "error",
                    "code": "INVALID_MESSAGE",
                    "message": "The message was not understood",
                    "fatal": False,
                }
            )
        elif isinstance(message, LiveInterruptMessage):
            await conversation.interrupt(discard=message.discard)
        elif message.type == "end_of_utterance":
            await conversation.end_utterance()
        else:
            return


async def _receive(websocket: WebSocket) -> str | bytes:
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        raise ClientGone
    text = message.get("text")
    return message["bytes"] if text is None else text


def _parse(received: str | bytes) -> LiveMessage | None:
    if isinstance(received, bytes):
        return None
    try:
        return parse_live_message(received)
    except ValidationError:
        return None


async def _send_fatal(client: WebSocketClient, code: str, message: str) -> None:
    try:
        await client.send_event({"type": "error", "code": code, "message": message, "fatal": True})
    except ClientGone:
        pass
