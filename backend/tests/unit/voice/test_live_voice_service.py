"""Unit tests for connections that replace each other on one live conversation."""

from __future__ import annotations

import asyncio
import json

import pytest
from voice.application.ports.live_store_port import LiveAgent, LiveStorePort, LiveVoiceError
from voice.application.services import live_voice_service
from voice.application.services.live_voice_service import LiveVoiceService, replaced_error
from voice.infrastructure.adapters.fake_stt_adapter import FakeSTTAdapter
from voice.infrastructure.adapters.fake_tts_adapter import FakeTTSAdapter
from voice.presentation.api.websocket_client import WebSocketClient


class MemoryStore(LiveStorePort):
    """Keeps the messages of the only conversation."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []
        self.open_sessions = 0
        self.most_open_sessions = 0

    async def get_agent(self, agent_id):
        return LiveAgent(agent_id, "workspace", "Asha", max_concurrent_sessions=1)

    async def open_session(self, agent, conversation_id, language):
        self.open_sessions += 1
        self.most_open_sessions = max(self.most_open_sessions, self.open_sessions)
        await asyncio.sleep(0.01)
        return "session", conversation_id or "conversation"

    async def add_message(self, conversation_id, role, content):
        self.messages.append((role, content))

    async def stream_reply(self, agent, conversation_id, text, language):
        yield "One. "
        yield "Two."

    async def record_turn(self, turn):
        pass

    async def close_session(self, session_id, error_message=""):
        await asyncio.sleep(0.01)
        self.open_sessions -= 1


class Socket:
    """A WebSocket whose peer may have stopped accepting sound."""

    def __init__(self, stuck: bool = False) -> None:
        self.events: list[str] = []
        self.stuck = stuck
        self.sending_audio = asyncio.Event()

    async def send_text(self, data: str) -> None:
        self.events.append(json.loads(data)["type"])

    async def send_bytes(self, data: bytes) -> None:
        self.sending_audio.set()
        if self.stuck:
            await asyncio.Event().wait()


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def service(store) -> LiveVoiceService:
    return LiveVoiceService(store, FakeSTTAdapter(), FakeTTSAdapter())


async def connect(service, socket, conversation_id, opened=None, say=None) -> None:
    """Behave like the controller: stay until replaced."""
    async with service.session(
        WebSocketClient(socket), "tenant", "agent", conversation_id, "en-IN"
    ) as conversation:
        if say:
            await conversation.add_text(say)
        if opened:
            opened.set()
        await conversation.replaced.wait()
        raise replaced_error()


def test_dead_connection_with_a_full_buffer_does_not_block_its_successor(
    service, store, monkeypatch
):
    monkeypatch.setattr(live_voice_service, "_REPLACEMENT_GRACE_SECONDS", 0.05)

    async def run() -> None:
        dead = Socket(stuck=True)
        first = asyncio.create_task(connect(service, dead, None, say="Count"))
        await dead.sending_audio.wait()
        opened = asyncio.Event()
        second = asyncio.create_task(connect(service, Socket(), "conversation", opened))
        async with asyncio.timeout(3):
            await opened.wait()
        assert isinstance((await asyncio.gather(first, return_exceptions=True))[0], LiveVoiceError)
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)

    asyncio.run(run())
    assert store.messages == [("CUSTOMER", "Count")]
    assert store.open_sessions == 0


def test_simultaneous_connections_leave_only_the_latest(service, store):
    async def run() -> None:
        opened = [asyncio.Event() for _ in range(4)]
        first = asyncio.create_task(connect(service, Socket(), None, opened[0]))
        await opened[0].wait()
        others = [
            asyncio.create_task(connect(service, Socket(), "conversation", event))
            for event in opened[1:]
        ]
        async with asyncio.timeout(3):
            await opened[-1].wait()
            replaced = await asyncio.gather(first, *others[:-1], return_exceptions=True)
        assert [error.code for error in replaced] == ["REPLACED"] * 3
        assert not others[-1].done()
        others[-1].cancel()
        await asyncio.gather(others[-1], return_exceptions=True)

    asyncio.run(run())
    assert store.most_open_sessions == 1
    assert not service._connections
    assert not service._running
