"""API tests for live voice: complete turns over HTTP and conversations over the WebSocket."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import time
import wave

import pytest
from sqlalchemy import text
from starlette.websockets import WebSocketDisconnect
from voice.application.services import live_voice_service
from voice.domain.ports.stt_port import TranscriptionResult
from voice.infrastructure.adapters.gemini_llm_adapter import LLMProviderError
from voice.presentation.api import live_controller

TURN = "/api/v1/voice/turn"
LIVE = "/api/v1/voice/live"


@pytest.fixture
def client(make_client):
    return make_client("agent", "quickstart", "conversation", "voice", "live")


@pytest.fixture
def make_agent(client):
    def factory(tenant, name: str = "Asha") -> str:
        response = client.post(
            "/api/v1/agents/quickstart",
            json={"workspace_id": tenant.workspace_id, "name": name},
            headers=tenant.headers,
        )
        assert response.status_code == 201, response.text
        return response.json()["id"]

    return factory


class ScriptedLLM:
    """Language model double: streams scripted pieces and remembers what it was asked."""

    def __init__(self, *pieces: str, pause: float = 0.0, error: Exception | None = None) -> None:
        self.pieces = pieces
        self.pause = pause
        self.error = error
        self.requests: list[dict] = []
        self.closed = 0

    async def generate_response_stream(self, **request):
        self.requests.append(request)
        try:
            for piece in self.pieces:
                yield piece
                await asyncio.sleep(self.pause)
            if self.error:
                raise self.error
        finally:
            self.closed += 1


@pytest.fixture
def use_llm(client):
    def factory(*pieces: str, **options) -> ScriptedLLM:
        llm = ScriptedLLM(*pieces, **options)
        client.app.state.runtime.__dict__["llm"] = llm
        return llm

    return factory


class Call:
    """A connected client that understands the wire format."""

    def __init__(self, websocket) -> None:
        self.websocket = websocket

    def send(self, type: str, **fields) -> None:
        self.websocket.send_text(json.dumps({"type": type, **fields}))

    def say(self, *frames: bytes) -> None:
        for frame in frames:
            self.websocket.send_bytes(frame)
        self.send("end_of_utterance")

    def receive(self) -> dict:
        event = self.websocket.receive_json()
        if event["type"] == "audio":
            event["wav"] = self.websocket.receive_bytes()
        return event

    def until(self, *types: str) -> list[dict]:
        events = [self.receive()]
        while events[-1]["type"] not in types:
            events.append(self.receive())
        return events


def connect(client):
    return client.websocket_connect(LIVE)


def start(websocket, tenant, agent_id, **fields) -> Call:
    call = Call(websocket)
    call.send("start", token=token_of(tenant), agent_id=agent_id, **fields)
    return call


def token_of(tenant) -> str:
    return tenant.headers["Authorization"].removeprefix("Bearer ")


def refused(client, first_message: str | bytes) -> dict:
    """Send a first message and return the fatal error that must follow."""
    with connect(client) as websocket:
        if isinstance(first_message, bytes):
            websocket.send_bytes(first_message)
        else:
            websocket.send_text(first_message)
        error = websocket.receive_json()
        assert error["type"] == "error" and error["fatal"] is True
        with pytest.raises(WebSocketDisconnect):
            websocket.receive_json()
        return error


def messages(client, tenant, conversation_id: str) -> list[tuple[str, str]]:
    response = client.get(
        f"/api/v1/conversations/{conversation_id}/messages", headers=tenant.headers
    )
    assert response.status_code == 200, response.text
    return [(m["participant_role"], m["content"]) for m in response.json()]


def voice_session(client, tenant, session_id: str, until_status: str | None = None) -> dict:
    """Read the stored session; closing happens after the client has hung up."""
    deadline = time.monotonic() + 5
    while True:
        response = client.get(f"/api/v1/voice/sessions/{session_id}", headers=tenant.headers)
        assert response.status_code == 200, response.text
        session = response.json()
        if until_status in (None, session["status"]) or time.monotonic() > deadline:
            return session
        time.sleep(0.05)


def types(events: list[dict]) -> list[str]:
    return [event["type"] for event in events]


# ── A normal conversation ─────────────────────────────────────────────────────


def test_spoken_turn_is_answered_sentence_by_sentence(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    use_llm("Hello ", "Ravi! How ", "can I help")
    with connect(client) as websocket:
        call = start(websocket, tenant, agent_id, language="auto", conversation_id=None)
        ready = call.receive()
        assert ready["type"] == "ready"
        assert ready["agent"] == {"id": agent_id, "name": "Asha"}

        call.say(b"Hi, ", b"I am Ravi")
        events = call.until("turn_end")
        assert events[0] == {
            "type": "transcript",
            "turn": 1,
            "text": "Hi, I am Ravi",
            "language": "en-IN",
            "stt_ms": events[0]["stt_ms"],
        }
        assert "".join(e["delta"] for e in events if e["type"] == "agent_text") == (
            "Hello Ravi! How can I help"
        )
        spoken = [e for e in events if e["type"] == "audio"]
        assert [(e["turn"], e["seq"], e["text"]) for e in spoken] == [
            (1, 0, "Hello Ravi!"),
            (1, 1, "How can I help"),
        ]
        for event in spoken:
            with wave.open(io.BytesIO(event["wav"])) as wav_file:
                assert event["text"].encode() in wav_file.readframes(10_000)
        end = events[-1]
        assert end["text"] == "Hello Ravi! How can I help"
        metrics = end["metrics"]
        assert set(metrics) == {"stt_ms", "first_audio_ms", "llm_ms", "total_ms"}
        assert 0 < metrics["first_audio_ms"] <= metrics["total_ms"]
        call.send("stop")
        with pytest.raises(WebSocketDisconnect) as closed:
            call.receive()
        assert closed.value.code == 1000

    assert messages(client, tenant, ready["conversation_id"]) == [
        ("CUSTOMER", "Hi, I am Ravi"),
        ("AGENT", "Hello Ravi! How can I help"),
    ]
    session = voice_session(client, tenant, ready["session_id"], "ENDED")
    assert session["status"] == "ENDED"
    assert session["conversation_id"] == ready["conversation_id"]
    assert [(t["speaker_role"], t["transcript"], t["agent_response_text"]) for t in session["turns"]] == [
        ("USER", "Hi, I am Ravi", ""),
        ("AGENT", "", "Hello Ravi! How can I help"),
    ]
    assert all(t["is_completed"] for t in session["turns"])
    assert session["metrics"]["total_turns"] == 2
    assert session["metrics"]["average_latency_ms"] > 0
    streams = {s["stream_type"]: s for s in session["streams"]}
    assert streams["INBOUND"]["total_bytes_processed"] == len(b"Hi, I am Ravi")
    assert streams["OUTBOUND"]["chunks_processed"] == 2
    assert not any(s["is_active"] for s in session["streams"])


def test_typed_and_spoken_turns_share_the_history(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    llm = use_llm("Noted.")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.send("text", text="  My name is Ravi \x00 ")
        events = call.until("turn_end")
        assert events[0]["text"] == "My name is Ravi"
        assert events[0]["stt_ms"] == 0
        call.say(b"What is my name?")
        assert call.until("turn_end")[-1]["turn"] == 2

    assert llm.requests[1]["prompt_text"] == "What is my name?"
    assert llm.requests[1]["conversation_context"] == [
        {"role": "user", "content": "My name is Ravi"},
        {"role": "assistant", "content": "Noted."},
    ]
    assert llm.closed == 2
    assert [role for role, _ in messages(client, tenant, ready["conversation_id"])] == [
        "CUSTOMER",
        "AGENT",
    ] * 2


def test_conversation_continues_after_reconnecting(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    llm = use_llm("Yes.")
    with connect(client) as websocket:
        call = start(websocket, tenant, agent_id)
        conversation_id = call.receive()["conversation_id"]
        call.send("text", text="First")
        call.until("turn_end")
    with connect(client) as websocket:
        call = start(websocket, tenant, agent_id, conversation_id=conversation_id)
        assert call.receive()["conversation_id"] == conversation_id
        call.send("text", text="Second")
        call.until("turn_end")
    assert [turn["content"] for turn in llm.requests[1]["conversation_context"]] == ["First", "Yes."]


def test_telugu_is_recognised_and_answered_in_telugu(client, make_tenant, make_agent):
    tenant = make_tenant()
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        call.receive()
        call.say("నమస్కారం, ధర ఎంత?".encode())
        events = call.until("turn_end")
    assert events[0]["language"] == "te-IN"
    # The danda-free Telugu reply of the fake model has two sentences.
    assert [e["text"] for e in events if e["type"] == "audio"] == [
        "నమస్కారం!",
        "నేను మీకు ఎలా సహాయపడగలను?",
    ]
    assert b":te-IN:" in next(e["wav"] for e in events if e["type"] == "audio")


def test_silence_is_not_a_turn(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    llm = use_llm("Hm?")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.say(bytes(3200))
        assert call.receive() == {"type": "no_speech"}
        call.send("end_of_utterance")
        assert call.receive() == {"type": "no_speech"}
        call.send("text", text="Hello")
        assert call.until("turn_end")[-1]["type"] == "turn_end"
    assert len(llm.requests) == 1
    assert len(messages(client, tenant, ready["conversation_id"])) == 2


# ── Interruptions ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["interrupt", "speech", "text"])
def test_interrupted_reply_keeps_only_what_was_heard(
    client, make_tenant, make_agent, use_llm, monkeypatch, how
):
    tenant = make_tenant()
    llm = use_llm("One. ", "Two. ", "Three. ", pause=0.05)
    # Each sentence takes ten seconds to say, so only the first one can have been heard.
    monkeypatch.setattr(live_voice_service, "wav_duration_seconds", lambda wav: 10.0)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.send("text", text="Count")
        seen = call.until("audio")
        while seen[-1]["text"] != "Two.":
            seen += call.until("audio")

        if how == "interrupt":
            call.send("interrupt")
        elif how == "speech":
            websocket.send_bytes(b"Stop ")
        else:
            call.send("text", text="Stop now")
        events = call.until("interrupted")
        assert events[-1] == {"type": "interrupted", "turn": 1}
        assert "turn_end" not in types(events)

        monkeypatch.undo()
        llm.pieces = ("Okay.",)
        if how != "text":
            call.say(b"now" if how == "speech" else b"Stop now")
        events = call.until("turn_end")
        assert events[0]["text"] == "Stop now"
        assert {e["turn"] for e in events} == {2}

    assert messages(client, tenant, ready["conversation_id"]) == [
        ("CUSTOMER", "Count"),
        ("AGENT", "One."),
        ("CUSTOMER", "Stop now"),
        ("AGENT", "Okay."),
    ]
    assert llm.closed == 2


def test_turn_ends_only_after_the_answer_was_played(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    use_llm("One. Two.")
    monkeypatch.setattr(live_voice_service, "wav_duration_seconds", lambda wav: 0.3)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        call.receive()
        call.send("text", text="Count")
        call.until("audio")
        started = time.monotonic()
        end = call.until("turn_end")[-1]
        assert time.monotonic() - started > 0.5
        assert end["metrics"]["total_ms"] < 500, "waiting for playback is not latency"


def test_interrupting_a_finished_answer_is_confirmed(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    use_llm("Done.")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.send("interrupt")  # nothing to confirm yet
        call.send("text", text="Go")
        assert call.until("turn_end", "interrupted")[-1]["type"] == "turn_end"
        call.send("interrupt")
        assert call.receive() == {"type": "interrupted", "turn": 1}
    assert messages(client, tenant, ready["conversation_id"])[-1] == ("AGENT", "Done.")


def test_speech_continued_during_transcription_is_joined(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    use_llm("Sure.")
    stt = client.app.state.runtime.stt
    transcribe = stt.transcribe_detailed

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.4)
        return await transcribe(*args, **kwargs)

    monkeypatch.setattr(stt, "transcribe_detailed", slow)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.say(b"I would like ")
        call.send("interrupt")
        call.say(b"two tickets")
        events = call.until("turn_end")
        assert events[0] == {"type": "interrupted", "turn": 1}
        assert events[1]["text"] == "I would like two tickets"
    assert messages(client, tenant, ready["conversation_id"])[0] == (
        "CUSTOMER",
        "I would like two tickets",
    )


@pytest.fixture
def slow_stt(client, monkeypatch):
    """Recognition that takes a while and reports how many seconds of speech it was given."""

    async def transcribe(chunk, *args, **kwargs):
        await asyncio.sleep(0.4)
        return TranscriptionResult(text=f"{len(chunk.payload) / 32000:g} seconds")

    monkeypatch.setattr(client.app.state.runtime.stt, "transcribe_detailed", transcribe)


def test_long_speech_with_short_pauses_is_heard_from_the_beginning(
    client, make_tenant, make_agent, use_llm, slow_stt
):
    tenant = make_tenant()
    use_llm("I see.")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        for seconds in (30, 30, 16):  # as the browser cuts it
            call.send("interrupt")
            call.say(b"ab" * 16000 * seconds)
        events = call.until("turn_end")
        assert types(events)[:3] == ["interrupted", "interrupted", "transcript"]
        assert events[2]["text"] == "76 seconds"
    assert messages(client, tenant, ready["conversation_id"])[0] == ("CUSTOMER", "76 seconds")


def test_too_long_joined_speech_is_refused_and_not_dropped_silently(
    client, make_tenant, make_agent, use_llm, slow_stt, monkeypatch
):
    tenant = make_tenant()
    use_llm("I see.")
    monkeypatch.setattr(live_voice_service, "MAX_JOINED_SECONDS", 60)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        call.receive()
        call.say(b"ab" * 16000 * 40)
        call.say(b"ab" * 16000 * 30)
        assert call.receive() == {"type": "interrupted", "turn": 1}
        error = call.receive()
        assert (error["code"], error["fatal"]) == ("PAYLOAD_TOO_LARGE", False)
        call.say(b"ab" * 16000 * 2)
        assert call.until("turn_end")[0]["text"] == "2 seconds"


@pytest.mark.parametrize(
    ("options", "heard"), [({}, "5 seconds"), ({"discard": False}, "5 seconds"), ({"discard": True}, "2 seconds")]
)
def test_only_an_explicit_stop_discards_unfinished_speech(
    client, make_tenant, make_agent, use_llm, slow_stt, options, heard
):
    tenant = make_tenant()
    use_llm("Sure.")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.say(b"ab" * 16000 * 3)
        call.send("interrupt", **options)
        assert call.receive() == {"type": "interrupted", "turn": 1}
        call.say(b"ab" * 16000 * 2)
        assert call.until("turn_end")[0]["text"] == heard
    assert messages(client, tenant, ready["conversation_id"]) == [
        ("CUSTOMER", heard),
        ("AGENT", "Sure."),
    ]


def allow_one_session(client, agent_id: str) -> None:
    async def update() -> None:
        async with client.app.state.database.session() as session:
            await session.execute(
                text("UPDATE agent_runtime_configs SET max_concurrent_sessions = 1 WHERE agent_id = :id"),
                {"id": agent_id},
            )
            await session.commit()

    client.portal.call(update)


def test_reconnecting_replaces_the_earlier_connection(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    allow_one_session(client, agent_id)  # the dead connection must not occupy the only place
    llm = use_llm("On Monday. ", "By truck.")
    monkeypatch.setattr(live_voice_service, "wav_duration_seconds", lambda wav: 10.0)
    with connect(client) as first:
        old = start(first, tenant, agent_id)
        ready = old.receive()
        old.send("text", text="When does my order ship?")
        while old.until("audio")[-1]["text"] != "By truck.":
            pass

        monkeypatch.undo()
        with connect(client) as second:
            new = start(second, tenant, agent_id, conversation_id=ready["conversation_id"])
            assert new.receive()["type"] == "ready"
            error = old.receive()
            assert (error["code"], error["fatal"]) == ("REPLACED", True)
            with pytest.raises(WebSocketDisconnect):
                old.receive()

            llm.pieces = ("Monday.",)
            new.send("text", text="Sorry?")
            new.until("turn_end")
    assert llm.requests[1]["conversation_context"] == [
        {"role": "user", "content": "When does my order ship?"},
        {"role": "assistant", "content": "On Monday."},
    ]
    assert messages(client, tenant, ready["conversation_id"]) == [
        ("CUSTOMER", "When does my order ship?"),
        ("AGENT", "On Monday."),
        ("CUSTOMER", "Sorry?"),
        ("AGENT", "Monday."),
    ]
    assert voice_session(client, tenant, ready["session_id"], "ENDED")["status"] == "ENDED"


def test_failed_attempt_with_another_agent_does_not_replace(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    use_llm("Yes.")
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        conversation_id = call.receive()["conversation_id"]
        attempt = {
            "type": "start",
            "token": token_of(tenant),
            "agent_id": make_agent(tenant, "Second"),
            "conversation_id": conversation_id,
        }
        assert refused(client, json.dumps(attempt))["code"] == "NOT_FOUND"
        call.send("text", text="Still there?")
        assert call.until("turn_end")[-1]["text"] == "Yes."


def test_disconnect_in_the_middle_of_a_reply_leaves_nothing_running(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    llm = use_llm("One. ", *["More. "] * 200, pause=0.05)
    monkeypatch.setattr(live_voice_service, "wav_duration_seconds", lambda wav: 10.0)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.send("text", text="Talk")
        call.until("audio")

    assert voice_session(client, tenant, ready["session_id"], "ENDED")["status"] == "ENDED"
    assert llm.closed == 1
    assert messages(client, tenant, ready["conversation_id"]) == [
        ("CUSTOMER", "Talk"),
        ("AGENT", "One."),
    ]

    async def live_tasks() -> list[str]:
        return [t.get_name() for t in asyncio.all_tasks() if t.get_name().startswith("live-turn")]

    assert client.portal.call(live_tasks) == []
    assert not client.app.state.live_voice._running
    assert not client.app.state.live_voice._connections


# ── Failures ──────────────────────────────────────────────────────────────────


def test_bad_token_and_forbidden_role(client, make_tenant, make_agent):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    begin = {"type": "start", "agent_id": agent_id}
    assert refused(client, json.dumps(begin | {"token": "nonsense"}))["code"] == "UNAUTHORIZED"
    reader = make_tenant(role="READ_ONLY", tenant=tenant)
    assert refused(client, json.dumps(begin | {"token": token_of(reader)}))["code"] == "FORBIDDEN"


def test_agents_and_conversations_of_others_do_not_exist(client, make_tenant, make_agent):
    tenant, other = make_tenant(), make_tenant()
    agent_id, second_agent = make_agent(tenant), make_agent(tenant, "Second")
    foreign_agent = make_agent(other)

    def conversation_of(owner, agent) -> str:
        with connect(client) as websocket:
            return start(websocket, owner, agent).receive()["conversation_id"]

    begin = {"type": "start", "token": token_of(tenant)}
    for fields in (
        {"agent_id": foreign_agent},
        {"agent_id": "missing"},
        {"agent_id": agent_id, "conversation_id": "missing"},
        {"agent_id": agent_id, "conversation_id": conversation_of(other, foreign_agent)},
        {"agent_id": agent_id, "conversation_id": conversation_of(tenant, second_agent)},
    ):
        assert refused(client, json.dumps(begin | fields))["code"] == "NOT_FOUND", fields


def test_ended_conversation_cannot_be_continued(client, make_tenant, make_agent):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    with connect(client) as websocket:
        conversation_id = start(websocket, tenant, agent_id).receive()["conversation_id"]
    ended = client.post(f"/api/v1/conversations/{conversation_id}/end", headers=tenant.headers, json={})
    assert ended.status_code == 200, ended.text
    begin = {"type": "start", "token": token_of(tenant), "agent_id": agent_id}
    error = refused(client, json.dumps(begin | {"conversation_id": conversation_id}))
    assert error["code"] == "INVALID_STATE"


def test_malformed_first_messages(client, make_tenant, make_agent, monkeypatch):
    tenant = make_tenant()
    begin = {"type": "start", "token": token_of(tenant), "agent_id": make_agent(tenant)}
    for message in (
        "not json",
        "[]",
        '{"type": "text", "text": "hi"}',
        json.dumps({"type": "start"}),
        json.dumps(begin | {"agent_id": "a\x00b"}),
        json.dumps(begin | {"conversation_id": 7}),
        b"\x00\x01",
    ):
        assert refused(client, message)["code"] == "INVALID_MESSAGE", message
    unsupported = refused(client, json.dumps(begin | {"language": "fr-FR"}))
    assert unsupported["code"] == "UNSUPPORTED_LANGUAGE"

    monkeypatch.setattr(live_controller, "START_TIMEOUT_SECONDS", 0.05)
    with connect(client) as websocket:
        assert websocket.receive_json()["code"] == "TIMEOUT"


def test_garbage_and_oversized_input_do_not_end_the_call(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    use_llm("Fine.")
    monkeypatch.setattr(live_voice_service, "MAX_UTTERANCE_SECONDS", 1)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        call.receive()

        def error() -> str:
            event = call.receive()
            assert event["type"] == "error" and event["fatal"] is False
            return event["code"]

        for garbage in ("{", "null", '{"type": "dance"}', '{"type": "text"}', '{"type": "start"}'):
            websocket.send_text(garbage)
            assert error() == "INVALID_MESSAGE"
        call.send("text", text=" \x00 ")
        assert error() == "VALIDATION_ERROR"
        call.send("text", text="x" * 4001)
        assert error() == "PAYLOAD_TOO_LARGE"

        call.say(*[b"a" * 8000] * 6)
        assert error() == "PAYLOAD_TOO_LARGE"
        call.say(b"Still there?")
        events = call.until("turn_end")
        assert events[0]["text"] == "Still there?"


def test_provider_failures_are_reported_without_details(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    use_llm("The price is. ", error=LLMProviderError("The language model is busy"))
    runtime = client.app.state.runtime

    async def broken(*args, **kwargs):
        raise RuntimeError("secret path C:/models")

    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        ready = call.receive()
        call.send("text", text="Price?")
        assert call.until("error")[-1] == {
            "type": "error",
            "code": "LLM_PROVIDER_ERROR",
            "message": "The language model is busy",
            "fatal": False,
        }

        use_llm("Ten rupees. ", "Anything else?")
        with monkeypatch.context() as patch:
            patch.setattr(runtime.tts, "synthesize_speech", broken)
            call.send("text", text="And now?")
            events = call.until("error")
            assert types(events)[-2:] == ["turn_end", "error"]
            assert events[-2]["text"] == "Ten rupees. Anything else?"
            assert events[-2]["metrics"]["first_audio_ms"] is None
            assert (events[-1]["code"], events[-1]["message"]) == (
                "TTS_FAILURE",
                "Speech synthesis failed",
            )
        with monkeypatch.context() as patch:
            patch.setattr(runtime.stt, "transcribe_detailed", broken)
            call.say(b"Hello?")
            failure = call.receive()
            assert (failure["code"], failure["message"]) == (
                "STT_FAILURE",
                "Speech recognition failed",
            )
        call.say(b"Thanks")
        assert call.until("turn_end")[-1]["type"] == "turn_end"

    assert ("AGENT", "Ten rupees. Anything else?") in messages(
        client, tenant, ready["conversation_id"]
    )


def test_agent_that_is_not_ready_says_why(client, make_tenant):
    tenant = make_tenant()
    draft = client.post(
        "/api/v1/agents",
        json={"workspace_id": tenant.workspace_id, "name": "Draft", "type": "SUPPORT"},
        headers=tenant.headers,
    )
    assert draft.status_code == 201, draft.text
    with connect(client) as websocket:
        call = start(websocket, tenant, draft.json()["id"])
        assert call.receive()["type"] == "ready"
        call.send("text", text="Hello")
        assert call.until("error")[-1]["code"] in ("AGENT_NOT_FOUND", "PROMPT_NOT_PUBLISHED")


def test_number_of_simultaneous_calls_is_limited(client, make_tenant, make_agent, monkeypatch):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    begin = {"type": "start", "token": token_of(tenant), "agent_id": agent_id}
    monkeypatch.setattr(live_voice_service, "MAX_SESSIONS_PER_TENANT", 1)
    with connect(client) as websocket:
        session_id = start(websocket, tenant, agent_id).receive()["session_id"]
        assert refused(client, json.dumps(begin))["code"] == "RATE_LIMITED"
        other = make_tenant()
        with connect(client) as second:
            assert start(second, other, make_agent(other)).receive()["type"] == "ready"
    voice_session(client, tenant, session_id, "ENDED")
    with connect(client) as websocket:
        assert start(websocket, tenant, agent_id).receive()["type"] == "ready"


def test_limit_of_the_agent_applies(client, make_tenant, make_agent):
    tenant = make_tenant()
    agent_id = make_agent(tenant)

    allow_one_session(client, agent_id)
    with connect(client) as websocket:
        assert start(websocket, tenant, agent_id).receive()["type"] == "ready"
        begin = {"type": "start", "token": token_of(tenant), "agent_id": agent_id}
        assert refused(client, json.dumps(begin))["code"] == "RATE_LIMITED"
        with connect(client) as second:
            assert start(second, tenant, make_agent(tenant, "Second")).receive()["type"] == "ready"


def test_idle_connection_is_closed_but_not_during_an_answer(
    client, make_tenant, make_agent, use_llm, monkeypatch
):
    tenant = make_tenant()
    use_llm("Slow. ", "Answer.", pause=0.4)
    monkeypatch.setattr(live_controller, "IDLE_TIMEOUT_SECONDS", 0.2)
    with connect(client) as websocket:
        call = start(websocket, tenant, make_agent(tenant))
        call.receive()
        call.send("text", text="Hello")
        assert call.until("turn_end", "error")[-1]["type"] == "turn_end"
        error = call.receive()
        assert (error["code"], error["fatal"]) == ("IDLE_TIMEOUT", True)


# ── POST /voice/turn ──────────────────────────────────────────────────────────


def post_turn(client, tenant, agent_id: str, audio: bytes = b"Hello there", **fields):
    return client.post(
        TURN,
        data={"agent_id": agent_id} | fields,
        files={"audio": ("speech.webm", audio, "audio/webm")},
        headers=tenant.headers,
    )


def test_turn_over_http(client, make_tenant, make_agent, use_llm):
    tenant = make_tenant()
    agent_id = make_agent(tenant)
    llm = use_llm()

    async def generate_response(**request):
        llm.requests.append(request)
        return f"Answer {len(llm.requests)}."

    llm.generate_response = generate_response
    first = post_turn(client, tenant, agent_id)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["transcript"], body["language"]) == ("Hello there", "en-IN")
    assert body["response_text"] == "Answer 1."
    assert base64.b64decode(body["audio_base64"]).startswith(b"RIFF")
    assert set(body["metrics"]) == {"stt_ms", "llm_ms", "tts_ms", "total_ms"}

    second = post_turn(
        client, tenant, agent_id, b"And more", conversation_id=body["conversation_id"], language="te"
    )
    assert second.status_code == 200, second.text
    assert second.json()["conversation_id"] == body["conversation_id"]
    assert second.json()["language"] == "te-IN"
    assert [t["content"] for t in llm.requests[1]["conversation_context"]] == [
        "Hello there",
        "Answer 1.",
    ]
    assert messages(client, tenant, body["conversation_id"]) == [
        ("CUSTOMER", "Hello there"),
        ("AGENT", "Answer 1."),
        ("CUSTOMER", "And more"),
        ("AGENT", "Answer 2."),
    ]


def test_turn_over_http_is_protected(client, make_tenant, make_agent):
    tenant, other = make_tenant(), make_tenant()
    agent_id = make_agent(tenant)
    conversation_id = post_turn(client, tenant, agent_id).json()["conversation_id"]

    anonymous = client.post(TURN, data={"agent_id": agent_id}, files={"audio": b"Hi"})
    assert anonymous.status_code == 401
    assert post_turn(client, make_tenant("READ_ONLY", tenant), agent_id).status_code == 403
    assert post_turn(client, other, agent_id).status_code == 404
    foreign = make_agent(other)
    assert post_turn(client, other, foreign, conversation_id=conversation_id).status_code == 404
    second_agent = make_agent(tenant, "Second")
    assert (
        post_turn(client, tenant, second_agent, conversation_id=conversation_id).status_code == 404
    )


def test_turn_over_http_with_bad_input(client, make_tenant, make_agent, monkeypatch):
    tenant = make_tenant()
    agent_id = make_agent(tenant)

    def failure(*args, **fields) -> tuple[int, str]:
        response = post_turn(client, tenant, agent_id, *args, **fields)
        return response.status_code, response.json()["detail"]["code"]

    assert failure(b"") == (400, "INVALID_AUDIO")
    assert failure(bytes(3200)) == (422, "STT_EMPTY_TRANSCRIPT")
    assert failure(language="fr-FR") == (422, "UNSUPPORTED_LANGUAGE")
    assert failure(conversation_id="missing") == (404, "NOT_FOUND")
    assert post_turn(client, tenant, "a b").status_code == 422
    monkeypatch.setattr(live_controller, "MAX_UPLOAD_BYTES", 5)
    assert failure(b"123456") == (413, "PAYLOAD_TOO_LARGE")

    listed = client.get(
        "/api/v1/conversations", params={"workspace_id": tenant.workspace_id}, headers=tenant.headers
    )
    assert listed.status_code == 200
    assert listed.json() == [], "failed turns start no conversation"
