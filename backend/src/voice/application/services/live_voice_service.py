"""
Live voice conversations: listening, answering sentence by sentence and being interrupted.

The transport (WebSocket) stays behind ``LiveClientPort`` and the database behind
``LiveStorePort``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

from shared.config.settings import settings
from shared.kernel.result import Error

from voice.application.commands.record_voice_turn import RecordVoiceTurnCommand
from voice.application.ports.live_client_port import ClientGone, LiveClientPort
from voice.application.ports.live_store_port import (
    LiveAgent,
    LiveStorePort,
    LiveVoiceError,
)
from voice.application.services.cancellation import finish_even_if_cancelled
from voice.application.services.languages import AUTO, supported_language
from voice.application.services.provider_errors import to_stt_error, to_tts_error
from voice.domain.ports.stt_port import STTPort
from voice.domain.ports.tts_port import TTSPort
from voice.domain.services.speech_text import (
    SentenceSplitter,
    clean_for_speech,
    speech_language,
)
from voice.domain.services.wav import wav_duration_seconds
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat

logger = logging.getLogger(__name__)

MAX_SESSIONS_PER_TENANT = 10
MAX_UTTERANCE_SECONDS = 60
# Somebody who talks on while being transcribed is heard as one utterance up to this length.
MAX_JOINED_SECONDS = 600
MAX_TEXT_LENGTH = 4000

_AUDIO_FORMAT = AudioFormat(sample_rate=16000, channels=1, encoding="pcm_s16le")
_BYTES_PER_SECOND = _AUDIO_FORMAT.sample_rate * 2

# How long a replaced connection may take to deliver what it is just sending.
_REPLACEMENT_GRACE_SECONDS = 2


class _Connection:
    """Tells the connections that use the same conversation about each other."""

    def __init__(self, client: LiveClientPort) -> None:
        self.client = client
        self.replaced = asyncio.Event()
        self.ended = asyncio.Event()

    async def replace(self) -> None:
        """Ask the connection to end, and return once it has stored what was said."""
        self.replaced.set()
        try:
            await asyncio.wait_for(self.ended.wait(), _REPLACEMENT_GRACE_SECONDS)
        except TimeoutError:
            # Typically a dead connection whose send buffer is full.
            self.client.abandon()
            await self.ended.wait()


class LiveVoiceService:
    """Opens live sessions and limits how many run at the same time."""

    def __init__(self, store: LiveStorePort, stt_port: STTPort, tts_port: TTSPort) -> None:
        self._store = store
        self._stt = stt_port
        self._tts = tts_port
        self._running: Counter[str] = Counter()
        # The latest connection of each conversation, by agent and conversation.
        self._connections: dict[tuple[str, str], _Connection] = {}

    @asynccontextmanager
    async def session(
        self,
        client: LiveClientPort,
        tenant_id: str,
        agent_id: str,
        conversation_id: str | None,
        language: str,
    ) -> AsyncIterator[LiveConversation]:
        """Run one live session; leaving the context ends it and stores what is left.

        The caller must have checked that the tenant owns the agent and the conversation, and
        must leave the context as soon as ``conversation.replaced`` is set: another connection
        that continues the same conversation is waiting for it. The latest connection wins,
        because an earlier one is usually dead without the server having noticed.

        Raises:
            LiveVoiceError: If the session cannot be started.
        """
        locale = supported_language(language)
        if locale is None:
            raise LiveVoiceError("UNSUPPORTED_LANGUAGE", f"Language '{language}' is not supported")
        agent = await self._store.get_agent(agent_id)

        connection = _Connection(client)
        try:
            if conversation_id is not None:
                # Before taking a slot: the earlier connection may occupy the last one.
                await self._take_over(connection, agent_id, conversation_id)
            with self._slot(f"tenant:{tenant_id}", MAX_SESSIONS_PER_TENANT), self._slot(
                f"agent:{agent_id}", agent.max_concurrent_sessions
            ):
                session_id, opened_id = await self._store.open_session(
                    agent, conversation_id, locale
                )
                if conversation_id is None:
                    self._connections[agent_id, opened_id] = connection
                conversation = LiveConversation(
                    session_id,
                    opened_id,
                    agent,
                    locale,
                    client,
                    self._store,
                    self._stt,
                    self._tts,
                    connection.replaced,
                )
                failure = ""
                try:
                    yield conversation
                except (ClientGone, LiveVoiceError):
                    raise
                except Exception:
                    failure = "Internal error"
                    raise
                finally:
                    await finish_even_if_cancelled(self._end(conversation, failure))
        finally:
            connection.ended.set()
            for key in [k for k, known in self._connections.items() if known is connection]:
                del self._connections[key]

    async def _take_over(
        self, connection: _Connection, agent_id: str, conversation_id: str
    ) -> None:
        """Make ``connection`` the only one of the conversation."""
        key = (agent_id, conversation_id)
        earlier = self._connections.get(key)
        # Registered before waiting, so that connections arriving meanwhile queue up behind it.
        self._connections[key] = connection
        if earlier is not None:
            await earlier.replace()
        if connection.replaced.is_set():
            raise replaced_error()

    async def _end(self, conversation: LiveConversation, failure: str) -> None:
        await conversation.close()
        try:
            await self._store.close_session(conversation.session_id, failure)
        except Exception:
            logger.exception("Voice session %s could not be closed", conversation.session_id)

    @contextmanager
    def _slot(self, key: str, limit: int) -> Iterator[None]:
        if self._running[key] >= limit:
            raise LiveVoiceError(
                "RATE_LIMITED", "Too many live conversations are running. Please try again later."
            )
        self._running[key] += 1
        try:
            yield
        finally:
            self._running[key] -= 1
            if not self._running[key]:
                del self._running[key]


def replaced_error() -> LiveVoiceError:
    """What the client of a replaced connection is told."""
    return LiveVoiceError("REPLACED", "The conversation was continued in another connection")


@dataclass
class _Turn:
    """One utterance of the customer and the agent's answer to it."""

    number: int
    language: str
    audio: bytes = b""
    transcript: str = ""
    confidence: float = 1.0
    started: float = field(default_factory=time.monotonic)
    task: asyncio.Task[None] | None = None
    # True once the outcome is decided. Until then an interruption decides it.
    concluded: bool = False

    reply: str = ""
    # Sentences handed to the client, each with the time at which it starts to be heard.
    spoken: list[tuple[str, float]] = field(default_factory=list)
    playback_ends: float = 0.0
    bytes_sent: list[int] = field(default_factory=list)
    speech_error: Error | None = None

    stt_ms: float = 0.0
    llm_ms: float = 0.0
    tts_ms: float = 0.0
    first_audio_ms: float | None = None

    def elapsed_ms(self) -> float:
        return round((time.monotonic() - self.started) * 1000, 1)

    def heard(self) -> str:
        """Return the part of the reply that has reached the customer by now."""
        if self.speech_error is not None:
            return self.reply.strip()  # it could only be read
        now = time.monotonic()
        return "".join(sentence for sentence, start in self.spoken if start <= now).strip()


class LiveConversation:
    """Turn-taking between one client and one agent.

    The caller feeds in what the client sends, one call at a time. Answers are produced by a
    background task per turn, so the client can interrupt at any moment.
    """

    def __init__(
        self,
        session_id: str,
        conversation_id: str,
        agent: LiveAgent,
        language: str,
        client: LiveClientPort,
        store: LiveStorePort,
        stt_port: STTPort,
        tts_port: TTSPort,
        replaced: asyncio.Event,
    ) -> None:
        self.replaced = replaced
        self.session_id = session_id
        self.conversation_id = conversation_id
        self.agent = agent
        self._language = language
        self._client = client
        self._store = store
        self._stt = stt_port
        self._tts = tts_port

        self._turn: _Turn | None = None
        self._turn_count = 0
        self._last_language = settings.default_language if language == AUTO else language
        self._incoming = bytearray()
        self._incoming_too_long = False
        # Speech that was not transcribed yet when its speaker went on talking.
        self._unfinished_speech = b""

    @property
    def is_busy(self) -> bool:
        """Whether an utterance is being answered or the answer is still being heard."""
        return self._turn is not None

    # ── What the client does ──────────────────────────────────────────────

    async def add_audio(self, pcm: bytes) -> None:
        """Receive a piece of speech. Speaking interrupts the agent."""
        if not pcm:
            return
        await self._stop_turn()
        if self._incoming_too_long:
            return
        self._incoming += pcm
        if len(self._incoming) > MAX_UTTERANCE_SECONDS * _BYTES_PER_SECOND:
            self._incoming.clear()
            self._incoming_too_long = True
            await self._send_error(
                Error(
                    "PAYLOAD_TOO_LARGE",
                    f"Please speak for at most {MAX_UTTERANCE_SECONDS} seconds at a time",
                )
            )

    async def end_utterance(self) -> None:
        """The customer stopped speaking: answer."""
        if self._incoming_too_long:
            self._incoming_too_long = False
            return
        audio, earlier = bytes(self._incoming), self._unfinished_speech
        self._incoming.clear()
        if not audio:
            await self._client.send_event({"type": "no_speech"})
            return
        audio = earlier + audio
        if len(audio) > MAX_JOINED_SECONDS * _BYTES_PER_SECOND:
            self._unfinished_speech = b""
            await self._send_error(
                Error(
                    "PAYLOAD_TOO_LARGE",
                    f"Please speak for at most {MAX_JOINED_SECONDS // 60} minutes at a time",
                )
            )
            return
        await self._start_turn(audio=audio)

    async def add_text(self, text: str) -> None:
        """Answer a typed message."""
        text = _storable(text)
        if not text:
            await self._send_error(Error("VALIDATION_ERROR", "The message is empty"))
        elif len(text) > MAX_TEXT_LENGTH:
            await self._send_error(
                Error(
                    "PAYLOAD_TOO_LARGE",
                    f"Messages can have at most {MAX_TEXT_LENGTH} characters",
                )
            )
        else:
            self._incoming.clear()
            await self._start_turn(transcript=text)

    async def interrupt(self, discard: bool = False) -> None:
        """Stop the agent; ``discard`` also forgets speech that was not transcribed yet."""
        interrupted = await self._stop_turn()
        if discard:
            self._unfinished_speech = b""
        if not interrupted and self._turn_count:
            # The answer was already complete. Confirm anyway: the client is waiting for it.
            await self._client.send_event({"type": "interrupted", "turn": self._turn_count})

    async def close(self) -> None:
        """Stop answering and store what was said. The client may be gone already."""
        await self._stop_turn(notify=False)

    # ── Turns ─────────────────────────────────────────────────────────────

    async def _start_turn(self, *, audio: bytes = b"", transcript: str = "") -> None:
        await self._stop_turn()
        self._unfinished_speech = b""
        self._turn_count += 1
        turn = _Turn(
            self._turn_count, self._last_language, audio=audio, transcript=transcript
        )
        if transcript and self._language == AUTO:
            turn.language = speech_language(transcript, self._last_language)
        self._turn = turn
        turn.task = asyncio.create_task(self._run(turn), name=f"live-turn-{turn.number}")

    async def _stop_turn(self, notify: bool = True) -> bool:
        """Interrupt the running turn; returns whether there was one to interrupt."""
        turn = self._turn
        if turn is None or turn.task is None:
            return False
        if not turn.concluded:
            turn.task.cancel()
        await asyncio.wait([turn.task])
        self._turn = None
        if turn.concluded:
            return False
        if not turn.transcript:
            self._unfinished_speech = turn.audio
        event = {"type": "interrupted", "turn": turn.number}
        await finish_even_if_cancelled(
            self._conclude(turn, turn.heard(), *([event] if notify else []))
        )
        return True

    async def _run(self, turn: _Turn) -> None:
        try:
            if turn.audio and not await self._recognise(turn):
                return
            await finish_even_if_cancelled(self._announce_transcript(turn))
            await self._reply(turn)
        except ClientGone:
            return  # close() follows and stores what was heard
        except LiveVoiceError as err:
            await self._fail(turn, Error(err.code, err.message))
        except Exception:
            logger.exception("Live turn failed in session %s", self.session_id)
            await self._fail(turn, Error("INTERNAL_ERROR", "Something went wrong on our side"))
        finally:
            if turn.concluded and self._turn is turn:
                self._turn = None

    async def _recognise(self, turn: _Turn) -> bool:
        """Transcribe the utterance; returns False if nothing was said."""
        try:
            result = await self._stt.transcribe_detailed(
                AudioChunk(payload=turn.audio), _AUDIO_FORMAT, language=self._language
            )
        except Exception as err:
            error = to_stt_error(err)
            raise LiveVoiceError(error.code, error.message) from err
        turn.stt_ms = turn.elapsed_ms()
        turn.transcript = _storable(result.text)
        if not turn.transcript:
            turn.concluded = True
            await self._client.send_event({"type": "no_speech"})
            return False
        turn.confidence = result.confidence
        turn.language = supported_language(result.language) or self._last_language
        return True

    async def _announce_transcript(self, turn: _Turn) -> None:
        self._last_language = turn.language
        await self._store.add_message(self.conversation_id, "CUSTOMER", turn.transcript)
        await self._client.send_event(
            {
                "type": "transcript",
                "turn": turn.number,
                "text": turn.transcript,
                "language": turn.language,
                "stt_ms": turn.stt_ms,
            }
        )

    async def _reply(self, turn: _Turn) -> None:
        """Generate the answer and speak each sentence as soon as it is complete."""
        splitter = SentenceSplitter()
        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        speaker = asyncio.create_task(self._speak(turn, sentences))
        requested = time.monotonic()
        try:
            async with aclosing(
                self._store.stream_reply(
                    self.agent, self.conversation_id, turn.transcript, turn.language
                )
            ) as deltas:
                async for delta in deltas:
                    delta = delta.replace("\x00", "")
                    turn.reply += delta
                    await self._client.send_event(
                        {"type": "agent_text", "turn": turn.number, "delta": delta}
                    )
                    for sentence in splitter.push(delta):
                        sentences.put_nowait(sentence)
            turn.llm_ms = round((time.monotonic() - requested) * 1000, 1)
            for sentence in splitter.flush():
                sentences.put_nowait(sentence)
            sentences.put_nowait(None)
            await speaker
        finally:
            speaker.cancel()
            await asyncio.gather(speaker, return_exceptions=True)
        total_ms = turn.elapsed_ms()

        # The turn lasts until the answer has been heard: only then can it no longer be
        # interrupted, and the whole of it belongs in the conversation.
        await asyncio.sleep(max(0.0, turn.playback_ends - time.monotonic()))
        events: list[dict[str, Any]] = [
            {
                "type": "turn_end",
                "turn": turn.number,
                "text": turn.reply.strip(),
                "metrics": {
                    "stt_ms": turn.stt_ms,
                    "first_audio_ms": turn.first_audio_ms,
                    "llm_ms": turn.llm_ms,
                    "total_ms": total_ms,
                },
            }
        ]
        if turn.speech_error is not None:
            events.append(_error_event(turn.speech_error))
        await self._conclude(turn, turn.reply.strip(), *events)

    async def _speak(self, turn: _Turn, sentences: asyncio.Queue[str | None]) -> None:
        """Synthesize and send sentences until ``None`` arrives."""
        while (sentence := await sentences.get()) is not None:
            text = clean_for_speech(sentence)
            audio = b""
            if text and turn.speech_error is None:
                started = time.monotonic()
                try:
                    audio = await self._tts.synthesize_speech(
                        text=text,
                        voice_id="default",
                        audio_format=_AUDIO_FORMAT,
                        language=turn.language,
                    )
                    duration = wav_duration_seconds(audio)
                except Exception as err:
                    turn.speech_error = to_tts_error(err)
                    audio = b""
                turn.tts_ms += (time.monotonic() - started) * 1000

            if audio:
                await self._client.send_audio(
                    {
                        "type": "audio",
                        "turn": turn.number,
                        "seq": len(turn.bytes_sent),
                        "text": sentence.strip(),
                    },
                    audio,
                )
                turn.bytes_sent.append(len(audio))
                if turn.first_audio_ms is None:
                    turn.first_audio_ms = turn.elapsed_ms()

            starts = max(time.monotonic(), turn.playback_ends)
            turn.spoken.append((sentence, starts))
            if audio:
                turn.playback_ends = starts + duration

    async def _fail(self, turn: _Turn, error: Error) -> None:
        spoken = "".join(sentence for sentence, _ in turn.spoken).strip()
        await self._conclude(turn, spoken, _error_event(error))

    async def _conclude(self, turn: _Turn, reply: str, *events: dict[str, Any]) -> None:
        """Store the outcome of a turn, then tell the client."""
        turn.concluded = True
        try:
            if reply:
                await self._store.add_message(self.conversation_id, "AGENT", reply)
            if turn.transcript:
                await self._store.record_turn(
                    RecordVoiceTurnCommand(
                        session_id=self.session_id,
                        transcript=turn.transcript,
                        confidence=turn.confidence,
                        reply=reply,
                        audio_seconds=round(len(turn.audio) / _BYTES_PER_SECOND, 2),
                        bytes_received=len(turn.audio),
                        bytes_sent=tuple(turn.bytes_sent),
                        latency_ms=turn.first_audio_ms,
                        stt_ms=turn.stt_ms if turn.audio else None,
                        tts_ms=round(turn.tts_ms, 1) if turn.bytes_sent else None,
                    )
                )
        except LiveVoiceError as err:
            events = (*events, _error_event(Error(err.code, err.message)))
        except Exception:
            logger.exception("Turn %d of session %s was not stored", turn.number, self.session_id)
            events = (*events, _error_event(Error("INTERNAL_ERROR", "The turn was not saved")))
        try:
            for event in events:
                await self._client.send_event(event)
        except ClientGone:
            pass  # the caller notices when it next listens to the client

    async def _send_error(self, error: Error) -> None:
        await self._client.send_event(_error_event(error))


def _error_event(error: Error) -> dict[str, Any]:
    return {"type": "error", "code": error.code, "message": error.message, "fatal": False}


def _storable(text: str) -> str:
    """Drop what neither PostgreSQL nor JSON clients accept: NUL and lone surrogates."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8").strip()
