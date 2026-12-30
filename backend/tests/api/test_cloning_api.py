"""API tests for building agents from recordings and transcripts, on real PostgreSQL."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import asyncpg
import pytest
from app.database import Database
from app.runtime import Runtime
from app.services.agent_blueprint import (
    AgentBlueprint,
    BlueprintExample,
    BlueprintGoal,
    BlueprintObjection,
    BlueprintRule,
    BlueprintStage,
)
from cloning.application import blueprint_extractor, cloning_worker
from cloning.application.blueprint_extractor import HONESTY_RULE, ConversationNotes
from cloning.application.ports import StoreUnavailableError
from cloning.domain.cloning_job import CloningJob
from cloning.infrastructure.persistence.sqlalchemy_cloning_job_repository import (
    SqlAlchemyCloningJobRepository,
)
from cloning.infrastructure.worker_store import SqlWorkerStore
from shared.infrastructure.structured_llm import FakeStructuredLLM, StructuredLLMError
from shared.kernel.value_objects import EntityId, WorkspaceId
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from voice.domain.ports.stt_port import STTProviderError
from voice.infrastructure.adapters.fake_stt_adapter import FakeSTTAdapter

JOBS = "/api/v1/cloning/jobs"

TRANSCRIPT = """Agent: Good morning, Sunrise Dental, this is Priya. How can I help you?
Customer: Hi, I am Ravi, my number is 98480 22338. What does a cleaning cost?
Agent: A cleaning is 800 rupees. Shall I book you for tomorrow?"""


def blueprint(**changes) -> AgentBlueprint:
    values = {
        "persona_name": "Priya",
        "persona_role": "Receptionist",
        "industry": "Dental care",
        "description": "Answers calls for a dental clinic and books appointments.",
        "goals": [BlueprintGoal(name="Book an appointment")],
        "stages": [BlueprintStage(name="Greeting", description="Says good morning.")],
        "rules": [BlueprintRule(name="Cleaning price", action="Say that it is 800 rupees.")],
        "objections": [
            BlueprintObjection(
                trigger_phrase="That is expensive",
                category="PRICE",
                response_strategy="Explain what is included.",
            )
        ],
        "examples": [
            BlueprintExample(
                scenario="Price", user_input="What does it cost?", ideal_response="800 rupees."
            )
        ],
    }
    return AgentBlueprint(**{**values, **changes})


def recording(speech: str) -> bytes:
    """A WAV file in which the fake speech recognition hears ``speech``."""
    data = speech.encode()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(data + b"\x00" * (len(data) % 2))
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(blueprint_extractor, "RETRY_DELAYS_SECONDS", (0.0, 0.0))


@pytest.fixture
def client(make_client):
    return make_client("agent", "playbook", "prompt", "cloning")


@pytest.fixture
def tenant(make_tenant):
    return make_tenant()


@pytest.fixture
def llm(client):
    """The language model of the running app; it returns ``blueprint()`` unless told otherwise."""
    fake = FakeStructuredLLM(lambda prompt, schema: blueprint())
    client.app.state.runtime.structured_llm = fake
    return fake


@pytest.fixture
def execute(database_url):
    """Run one SQL statement directly and return its rows."""

    def runner(sql: str, *args) -> list[asyncpg.Record]:
        async def main() -> list[asyncpg.Record]:
            connection = await asyncpg.connect(database_url.replace("+asyncpg", ""))
            try:
                return await connection.fetch(sql, *args)
            finally:
                await connection.close()

        return asyncio.run(main())

    return runner


def post(client, tenant, *files: tuple[str, bytes], name="Front desk", workspace_id=None, **fields):
    data = {"workspace_id": workspace_id or tenant.workspace_id, "agent_name": name, **fields}
    return client.post(
        JOBS,
        data=data,
        files=[("files", (file_name, content)) for file_name, content in files] or None,
        headers=tenant.headers,
    )


def start(client, tenant, *files: tuple[str, bytes], **fields) -> dict:
    response = post(client, tenant, *files, **fields)
    assert response.status_code == 202, response.text
    return response.json()


def get(client, tenant, path):
    response = client.get(path, headers=tenant.headers)
    assert response.status_code == 200, response.text
    return response.json()


def wait_until(condition, timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError("Timed out")


def finish(client, tenant, job: dict) -> dict:
    """Poll like the web page does until the job has ended."""

    def ended():
        current = get(client, tenant, f"{JOBS}/{job['id']}")
        return current if current["status"] in ("COMPLETED", "FAILED") else None

    return wait_until(ended)


def stored_files(client) -> list[Path]:
    root = Path(client.app.state.settings.storage_dir)
    return [path for path in root.rglob("*") if path.is_file()]


# ── From files to an agent ────────────────────────────────────────────────────


def test_transcript_becomes_a_published_agent(client, tenant, llm):
    job = start(client, tenant, ("call.txt", TRANSCRIPT.encode()))
    assert job["status"] == "QUEUED"
    assert (job["progress"], job["agent_id"], job["blueprint"]) == (0, None, None)
    assert job["sources"] == [{"file_name": "call.txt", "kind": "text"}]
    assert (job["language"], job["error_message"]) == ("auto", "")

    done = finish(client, tenant, job)
    assert (done["status"], done["progress"]) == ("COMPLETED", 100), done
    assert done["blueprint"]["persona_name"] == "Priya"
    assert done["blueprint"]["rules"][-1] == HONESTY_RULE.model_dump()

    agent = get(client, tenant, f"/api/v1/agents/{done['agent_id']}")
    assert (agent["name"], agent["status"]) == ("Front desk", "PUBLISHED")
    prompt = get(client, tenant, f"/api/v1/prompts/{agent['prompt_id']}")
    assert "Say that it is 800 rupees." in json.dumps(prompt)
    assert "98480 22338" not in "".join(llm.prompts)
    assert "my number is [phone number]" in llm.prompts[0]


def test_recordings_and_transcripts_are_combined(client, tenant, llm, execute):
    job = start(
        client,
        tenant,
        ("one.wav", recording("Good morning, this is Sunrise Dental")),
        ("silence.wav", recording("")),
        ("two.txt", TRANSCRIPT.encode("utf-16")),
        ("three.txt", "Agent: It’s 800 rupees – all included".encode("cp1252")),
        language="en-IN",
    )
    assert [source["kind"] for source in job["sources"]] == ["audio", "audio", "text", "text"]
    assert finish(client, tenant, job)["status"] == "COMPLETED"

    *conversations, notes = llm.prompts
    assert len(conversations) == 3
    for text in ("Good morning, this is Sunrise Dental", "Shall I book you", "It’s 800 rupees –"):
        assert sum(text in prompt for prompt in conversations) == 1
    assert notes.count("<notes ") == 3

    # Customers' words are not kept once the agent exists.
    [row] = execute("SELECT sources FROM cloning_jobs WHERE id = $1", job["id"])
    assert [source["transcript"] for source in json.loads(row["sources"])] == [None] * 4
    assert stored_files(client) == []


@pytest.mark.parametrize(
    ("speech", "requested", "expected"),
    [
        ("నమస్కారం, సన్‌రైజ్ డెంటల్. appointment కావాలా?", "auto", "te-IN"),
        ("Good morning, Sunrise Dental", "auto", "en-IN"),
        ("Good morning, Sunrise Dental", "te-IN", "te-IN"),
    ],
)
def test_agent_speaks_the_language_of_the_conversations(
    client, tenant, llm, speech, requested, expected
):
    job = start(client, tenant, ("call.wav", recording(speech)), language=requested)
    agent = get(client, tenant, f"/api/v1/agents/{finish(client, tenant, job)['agent_id']}")
    assert agent["voice_config"]["language"] == expected


def test_personal_data_is_removed_from_the_blueprint(client, tenant, llm):
    llm.responder = lambda prompt, schema: blueprint(
        examples=[
            BlueprintExample(
                scenario="Callback",
                user_input="Call me on +91 98480-22338 or ravi@example.com",
                ideal_response="Your card 4111 1111 1111 1111 is noted.",
            )
        ]
    )
    done = finish(client, tenant, start(client, tenant, ("call.txt", b"Agent: hello")))
    [example] = done["blueprint"]["examples"]
    assert example["user_input"] == "Call me on [phone number] or [email address]"
    assert example["ideal_response"] == "Your card is noted."


def test_customers_names_do_not_reach_the_agent(client, tenant, llm):
    """The model forgets to leave them out, but lists them in its notes."""
    example = BlueprintExample(
        scenario="Greeting",
        user_input="I am Ravi Kumar, this is Priya's friend",
        ideal_response="Hello Ravi, this is Priya.",
    )

    def respond(prompt, schema):
        if schema is ConversationNotes:
            names = ["Ravi Kumar", "Priya", "customer"]
            return ConversationNotes(
                customer_names=names, representative_name="Priya", examples=[example]
            )
        notes = json.loads(prompt.partition(">\n")[2].partition("\n</notes>")[0])
        assert "customer_names" not in notes
        return blueprint(examples=notes["examples"])

    llm.responder = respond
    done = finish(client, tenant, start(client, tenant, ("call.txt", TRANSCRIPT.encode())))
    [learned] = done["blueprint"]["examples"]
    assert learned["user_input"] == "I am [customer], this is Priya's friend"
    assert learned["ideal_response"] == "Hello, this is Priya."


def test_long_conversations_are_split(client, tenant, llm, monkeypatch):
    monkeypatch.setattr(blueprint_extractor, "MAX_PROMPT_CHARS", 1_000)
    text = "\n".join(f"Agent: sentence number {n}." for n in range(100))
    job = start(client, tenant, ("long.txt", text.encode()))
    assert finish(client, tenant, job)["status"] == "COMPLETED"
    *parts, notes = llm.prompts
    assert len(parts) == 3
    assert all(f"number {n}." in "".join(parts) for n in range(100))
    assert notes.count("<notes ") == 3


def test_jobs_run_one_at_a_time_in_order(client, tenant, llm):
    active, seen = 0, []

    async def generate(prompt, schema, **options):
        nonlocal active
        active += 1
        assert active == 1
        await asyncio.sleep(0.05)
        if schema is AgentBlueprint:
            seen.append(prompt.split("call ")[1][0])
        active -= 1
        call = prompt.partition("Agent: ")[2][:6]
        return blueprint() if schema is AgentBlueprint else ConversationNotes(business=f"Agent: {call}")

    llm.generate = generate
    jobs = [
        start(client, tenant, ("a.txt", f"Agent: call {n}".encode()), name=f"Agent {n}")
        for n in range(3)
    ]
    assert [finish(client, tenant, job)["status"] for job in jobs] == ["COMPLETED"] * 3
    assert seen == ["0", "1", "2"]

    listed = get(client, tenant, f"{JOBS}?workspace_id={tenant.workspace_id}")
    assert [job["agent_name"] for job in listed] == ["Agent 2", "Agent 1", "Agent 0"]


# ── Failures ──────────────────────────────────────────────────────────────────


def assert_failed(client, tenant, job: dict, message: str) -> None:
    done = finish(client, tenant, job)
    assert done["status"] == "FAILED"
    assert message in done["error_message"]
    assert done["agent_id"] is None
    assert get(client, tenant, f"/api/v1/agents/workspace/{tenant.workspace_id}") == []
    assert stored_files(client) == []


def test_llm_failure_is_retried_and_then_reported(client, tenant, llm):
    failures = [StructuredLLMError("503 key=SECRET")] * 2

    def flaky(prompt, schema):
        if failures:
            raise failures.pop()
        return blueprint()

    llm.responder = flaky
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert finish(client, tenant, job)["status"] == "COMPLETED"


def test_llm_outage(client, tenant, llm):
    def fail(prompt, schema):
        raise StructuredLLMError("503 key=SECRET")

    llm.responder = fail
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert_failed(client, tenant, job, "The language model is not available at the moment")
    assert "SECRET" not in finish(client, tenant, job)["error_message"]
    assert len(llm.prompts) == 3


def test_unexpected_error_does_not_stop_the_worker(client, tenant, llm):
    llm.responder = lambda prompt, schema: 1 / 0
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert_failed(client, tenant, job, "Something went wrong on our side")

    llm.responder = lambda prompt, schema: blueprint()
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert finish(client, tenant, job)["status"] == "COMPLETED"


def test_nothing_learned(client, tenant, llm):
    llm.responder = lambda prompt, schema: AgentBlueprint()
    job = start(client, tenant, ("a.txt", b"La la la"))
    assert_failed(client, tenant, job, "No conversation between a representative and a customer")


def test_silent_recordings(client, tenant, llm):
    job = start(client, tenant, ("a.wav", recording("")))
    assert_failed(client, tenant, job, "Nobody speaks in these files")
    assert llm.prompts == []


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (STTProviderError("The audio could not be decoded", "INVALID_AUDIO"), "could not be decoded"),
        (RuntimeError("C:/secret/model.bin is missing"), "Speech recognition failed"),
    ],
)
def test_speech_recognition_failure(client, tenant, llm, monkeypatch, error, message):
    async def fail(*args, **options):
        raise error

    monkeypatch.setattr(client.app.state.runtime.stt, "transcribe_detailed", fail)
    job = start(client, tenant, ("a.wav", recording("hello")))
    assert_failed(client, tenant, job, f"'a.wav': {'The audio ' * ('decoded' in message)}{message}")


def set_plan_limit(execute, tenant, agents: int) -> None:
    execute(
        "UPDATE organizations SET plan_max_agents = $1 WHERE tenant_id = $2",
        agents,
        tenant.tenant_id,
    )


def test_plan_limit(client, tenant, llm, execute):
    """Refused before the upload is processed, and checked again when the agent is created."""
    set_plan_limit(execute, tenant, 0)
    response = post(client, tenant, ("a.txt", b"Agent: hello"))
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "PLAN_LIMIT_EXCEEDED"
    assert get(client, tenant, f"{JOBS}?workspace_id={tenant.workspace_id}") == []
    assert stored_files(client) == []

    def lower_limit(prompt, schema):
        thread = threading.Thread(target=set_plan_limit, args=(execute, tenant, 0))
        thread.start()
        thread.join()
        return blueprint()

    set_plan_limit(execute, tenant, 1)
    llm.responder = lower_limit
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert_failed(client, tenant, job, "Your plan allows 0 agents")


def test_plan_limit_counts_unfinished_jobs(client, tenant, llm, execute):
    """Also those of the organization's other workspaces, but not the job that is finishing."""
    other = str(uuid.uuid4())
    execute(
        "INSERT INTO workspaces (id, org_id, name, status, created_at)"
        " SELECT $1, org_id, 'Other', 'active', now() FROM workspaces WHERE id = $2",
        other,
        tenant.workspace_id,
    )
    release = threading.Event()

    async def generate(prompt, schema, **options):
        await asyncio.to_thread(release.wait, 10)
        return blueprint() if schema is AgentBlueprint else schema()

    llm.generate = generate
    set_plan_limit(execute, tenant, 2)
    file = ("a.txt", b"Agent: hello")
    jobs = [
        start(client, tenant, file, name="A"),
        start(client, tenant, file, name="B", workspace_id=other),
    ]
    refused = post(client, tenant, file, name="C")
    release.set()
    assert refused.status_code == 403
    assert refused.json()["detail"]["code"] == "PLAN_LIMIT_EXCEEDED"
    assert "counting those being built" in refused.json()["detail"]["message"]
    assert [finish(client, tenant, job)["status"] for job in jobs] == ["COMPLETED"] * 2


def test_simultaneous_uploads_share_the_plan_limit(client, tenant, llm, execute, monkeypatch):
    """Both pass the first check and store their files before either is queued."""
    set_plan_limit(execute, tenant, 1)
    storage = client.app.state.runtime.object_storage
    store, both = storage.store_object, threading.Barrier(2)

    async def store_together(*args):
        await asyncio.to_thread(both.wait, 10)
        return await store(*args)

    monkeypatch.setattr(storage, "store_object", store_together)
    file = ("a.txt", b"Agent: hello")
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda name: post(client, tenant, file, name=name), "AB"))
    assert sorted(response.status_code for response in responses) == [202, 403]
    [accepted] = [response.json() for response in responses if response.status_code == 202]
    assert finish(client, tenant, accepted)["status"] == "COMPLETED"
    assert stored_files(client) == []


def test_agent_names_are_unique(client, tenant, llm):
    release = threading.Event()

    async def generate(prompt, schema, **options):
        await asyncio.to_thread(release.wait, 10)
        return blueprint() if schema is AgentBlueprint else schema()

    llm.generate = generate
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    building = post(client, tenant, ("a.txt", b"Agent: hello"))
    release.set()
    finish(client, tenant, job)
    existing = post(client, tenant, ("a.txt", b"Agent: hello"))
    assert (building.status_code, existing.status_code) == (409, 409)
    assert "already being built" in building.json()["detail"]["message"]
    assert "already exists" in existing.json()["detail"]["message"]


# ── Restarts ──────────────────────────────────────────────────────────────────


class BlockingSTT(FakeSTTAdapter):
    """Hears the first ``limit`` recordings and then hangs, like a very long recording."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.heard: list[str] = []

    async def transcribe_detailed(self, chunk, audio_format, language=None, max_seconds=None):
        if len(self.heard) >= self.limit:
            await asyncio.sleep(3600)
        result = await super().transcribe_detailed(chunk, audio_format, language, max_seconds)
        self.heard.append(result.text)
        return result


def stop(client) -> None:
    client.__exit__(None, None, None)


def test_restart_continues_with_the_saved_transcripts(make_client, tenant, monkeypatch):
    llm = FakeStructuredLLM(lambda prompt, schema: blueprint())
    monkeypatch.setattr(Runtime, "structured_llm", llm)
    monkeypatch.setattr(Runtime, "stt", BlockingSTT(limit=1))
    first = make_client("agent", "cloning")
    job = start(first, tenant, *((f"{n}.wav", recording(f"Recording {n}")) for n in range(3)))
    wait_until(lambda: get(first, tenant, f"{JOBS}/{job['id']}")["progress"] > 5)
    stop(first)

    monkeypatch.setattr(Runtime, "stt", stt := BlockingSTT(limit=99))
    second = make_client("agent", "cloning")
    assert finish(second, tenant, job)["status"] == "COMPLETED"
    assert stt.heard == ["Recording 1", "Recording 2"]
    assert len(llm.prompts) == 4
    assert all(f"Recording {n}" in "".join(llm.prompts) for n in range(3))
    assert len(get(second, tenant, f"/api/v1/agents/workspace/{tenant.workspace_id}")) == 1


def refused_connection() -> Exception:
    return ConnectionRefusedError("connect call failed")


def starting_server() -> Exception:
    return asyncpg.CannotConnectNowError("the database system is starting up")


def stopping_server() -> Exception:
    error = Exception("terminating connection due to administrator command")
    error.sqlstate = "57P01"
    return DBAPIError("UPDATE", {}, error)


def lost_connection() -> Exception:
    return DBAPIError("UPDATE", {}, Exception("closed"), connection_invalidated=True)


@pytest.mark.parametrize(
    "outage", [refused_connection, starting_server, stopping_server, lost_connection]
)
@pytest.mark.parametrize("step", ["TRANSCRIBING", "ANALYZING", "BUILDING"])
def test_database_outage_only_delays_the_job(client, tenant, llm, monkeypatch, step, outage):
    """The first save of a result in ``step`` fails, and so does the next one."""
    monkeypatch.setattr(cloning_worker, "POLL_SECONDS", 0.05)
    monkeypatch.setattr(client.app.state.runtime, "stt", stt := BlockingSTT(limit=99))
    update, failures = SqlAlchemyCloningJobRepository.update, [outage(), outage()]

    async def unreliable(self, job):
        reached = {
            "TRANSCRIBING": len(stt.heard) == 2,
            "ANALYZING": len(llm.prompts) >= 1,
            "BUILDING": job.agent_id is not None,
        }
        if reached[step] and failures:
            raise failures.pop()
        await update(self, job)

    monkeypatch.setattr(SqlAlchemyCloningJobRepository, "update", unreliable)
    files = [(f"{n}.wav", recording(f"Recording {n}")) for n in range(3)]
    done = finish(client, tenant, start(client, tenant, *files))
    assert (done["status"], done["error_message"]) == ("COMPLETED", "")
    assert failures == []
    assert stt.heard.count("Recording 0") == 1, "Finished transcripts are kept"
    assert len(get(client, tenant, f"/api/v1/agents/workspace/{tenant.workspace_id}")) == 1
    assert stored_files(client) == []


def test_store_recognizes_real_outages(database_url, monkeypatch):
    job = CloningJob(EntityId(), WorkspaceId(), "A", "auto", sources=[])

    async def end_own_connection(self, job):
        await self._session.execute(select(func.pg_terminate_backend(func.pg_backend_pid())))

    async def save(url: str) -> None:
        database = Database(url, pooled=False)
        try:
            with pytest.raises(StoreUnavailableError):
                await SqlWorkerStore(database, None).save(job)
        finally:
            await database.dispose()

    asyncio.run(save("postgresql+asyncpg://postgres@127.0.0.1:1/none"))
    asyncio.run(save(database_url + "_missing"))
    monkeypatch.setattr(SqlAlchemyCloningJobRepository, "update", end_own_connection)
    asyncio.run(save(database_url))


def test_permanent_database_error_fails_the_job(client, tenant, llm, monkeypatch):
    """Trying again would not end, and pay for the analysis each time."""
    monkeypatch.setattr(cloning_worker, "POLL_SECONDS", 0.05)
    update = SqlAlchemyCloningJobRepository.update

    async def reject(self, job):
        if job.status == "BUILDING":
            error = Exception("invalid input")
            error.sqlstate = "22P02"
            raise DBAPIError("UPDATE", {}, error)
        await update(self, job)

    monkeypatch.setattr(SqlAlchemyCloningJobRepository, "update", reject)
    job = start(client, tenant, ("a.txt", b"Agent: hello"))
    assert_failed(client, tenant, job, "Something went wrong on our side")
    assert len(llm.prompts) == 2


def test_restart_while_building_creates_one_agent(make_client, tenant, monkeypatch, execute):
    """The process dies after the agent has been assembled, before the job is completed."""
    llm = FakeStructuredLLM(lambda prompt, schema: blueprint())
    monkeypatch.setattr(Runtime, "structured_llm", llm)
    update = SqlAlchemyCloningJobRepository.update
    reached = threading.Event()

    async def hang_on_completion(self, job):
        if job.agent_id:
            reached.set()
            await asyncio.sleep(3600)
        await update(self, job)

    with monkeypatch.context() as patch:
        patch.setattr(SqlAlchemyCloningJobRepository, "update", hang_on_completion)
        first = make_client("agent", "cloning")
        job = start(first, tenant, ("a.txt", b"Agent: hello"))
        assert reached.wait(20)
        assert get(first, tenant, f"{JOBS}/{job['id']}")["status"] == "BUILDING"
        stop(first)
    count = "SELECT count(*) FROM {} WHERE workspace_id = $1"
    tables = ("agents", "playbooks", "prompts")
    assert [execute(count.format(t), tenant.workspace_id)[0][0] for t in tables] == [0, 0, 0]

    second = make_client("agent", "cloning")
    done = finish(second, tenant, job)
    assert done["status"] == "COMPLETED"
    assert [execute(count.format(t), tenant.workspace_id)[0][0] for t in tables] == [1, 1, 1]
    assert len(llm.prompts) == 2, "The blueprint was saved and must not be paid for twice"


def test_recording_that_kills_the_process_is_given_up(make_client, tenant, monkeypatch):
    monkeypatch.setattr(Runtime, "stt", BlockingSTT(limit=0))
    client = make_client("agent", "cloning")
    job = start(client, tenant, ("deadly.wav", recording("boom")))
    for attempt in (1, 2, 3):

        def tried(client=client, attempt=attempt):
            return attempts_of(client, job) == attempt

        wait_until(tried)
        stop(client)
        client = make_client("agent", "cloning")
    assert_failed(client, tenant, job, "'deadly.wav' could not be processed")


def attempts_of(client, job) -> int:
    async def read() -> int:
        async with client.app.state.database.session() as session:
            stored = await SqlAlchemyCloningJobRepository(session).get_by_id(EntityId(job["id"]))
            return stored.sources[0].attempts

    return client.portal.call(read)


def test_two_processes_do_not_work_on_the_same_job(make_client, tenant, monkeypatch):
    release = threading.Event()
    calls = []

    class SlowLLM(FakeStructuredLLM):
        async def generate(self, prompt, schema, **options):
            calls.append(prompt)
            await asyncio.to_thread(release.wait, 10)
            return blueprint() if schema is AgentBlueprint else schema()

    monkeypatch.setattr(Runtime, "structured_llm", SlowLLM())
    first = make_client("agent", "cloning")
    job = start(first, tenant, ("a.txt", b"Agent: hello"))
    wait_until(lambda: calls)
    second = make_client("agent", "cloning")
    second.portal.call(second.app.state.cloning_worker.wake)
    time.sleep(0.5)
    release.set()
    assert finish(second, tenant, job)["status"] == "COMPLETED"
    assert len(calls) == 2


# ── Refused uploads ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("file", "status", "message"),
    [
        (("a.pdf", b"%PDF-1.7"), 415, "'a.pdf' cannot be used. Use one of: wav"),
        (("a", b"hello"), 415, "cannot be used"),
        (("a.mp3", b"MZ\x90\x00 a program"), 415, "'a.mp3' is not an audio file"),
        (("a.txt", b"\x00\x01\x02\x03"), 415, "'a.txt' is not a text file"),
        (("a.txt", b""), 400, "'a.txt' is empty"),
        (("a.txt", b"\xef\xbb\xbf \r\n "), 400, "'a.txt' is empty"),
        (("a.wav", b""), 400, "'a.wav' is empty"),
    ],
)
def test_unusable_files(client, tenant, file, status, message):
    response = post(client, tenant, ("good.txt", b"Agent: hello"), file)
    assert response.status_code == status, response.text
    assert message in response.json()["detail"]["message"]
    assert stored_files(client) == [], "The good file must not stay behind"
    assert get(client, tenant, f"{JOBS}?workspace_id={tenant.workspace_id}") == []


def test_file_count_and_sizes_are_limited(app_env, make_client, tenant):
    app_env.setenv("MAX_UPLOAD_MB", "1")
    client = make_client("cloning")
    megabyte = b"x" * 1024 * 1024
    too_many = post(client, tenant, *[("a.txt", b"Agent: hello")] * 21)
    too_large = post(client, tenant, ("a.txt", megabyte + b"x"))
    too_large_together = post(client, tenant, *[("a.txt", megabyte)] * 10)
    assert (too_many.status_code, too_large.status_code) == (400, 413)
    assert "Maximum number of files is 20" in too_many.json()["detail"]["message"]
    assert "Each file may have at most 1 MB" in too_large.json()["detail"]["message"]
    assert too_large_together.status_code == 413
    assert "together may have at most 10 MB" in too_large_together.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"name": " "}, 400),
        ({"name": "x" * 256}, 400),
        ({"name": "a\x00b"}, 400),
        ({"workspace_id": "a\x00b"}, 400),
        ({"language": "fr-FR"}, 422),
        ({"workspace_id": "unknown"}, 404),
    ],
)
def test_invalid_fields(client, tenant, fields, status):
    response = post(client, tenant, ("a.txt", b"Agent: hello"), **fields)
    assert response.status_code == status, response.text


def test_malformed_requests(client, tenant):
    assert post(client, tenant).status_code == 415  # without files httpx sends no multipart
    data = {"workspace_id": (None, tenant.workspace_id), "agent_name": (None, "Bot")}
    assert client.post(JOBS, files=data, headers=tenant.headers).status_code == 400
    headers = {**tenant.headers, "Content-Type": "multipart/form-data; boundary=b"}
    assert client.post(JOBS, content=b"garbage", headers=headers).status_code == 400
    assert client.get(JOBS, headers=tenant.headers).status_code == 422
    for path in (f"{JOBS}?workspace_id=%00", f"{JOBS}/%00"):
        assert client.get(path, headers=tenant.headers).status_code == 422


# ── Access ────────────────────────────────────────────────────────────────────


def test_other_tenants_see_nothing(client, tenant, llm, make_tenant):
    job = finish(client, tenant, start(client, tenant, ("a.txt", b"Agent: hello")))
    stranger = make_tenant()
    file = ("a.txt", b"Agent: hello")
    assert client.get(f"{JOBS}/{job['id']}", headers=stranger.headers).status_code == 404
    assert client.get(f"{JOBS}/unknown", headers=tenant.headers).status_code == 404
    url = f"{JOBS}?workspace_id={tenant.workspace_id}"
    assert client.get(url, headers=stranger.headers).status_code == 404
    foreign = post(client, stranger, file, workspace_id=tenant.workspace_id)
    assert foreign.status_code == 404
    assert get(client, stranger, f"{JOBS}?workspace_id={stranger.workspace_id}") == []


def test_authentication_and_roles(client, tenant, llm, make_tenant):
    job = finish(client, tenant, start(client, tenant, ("a.txt", b"Agent: hello")))
    anonymous = [
        client.post(JOBS, files={"files": ("a.txt", b"x")}),
        client.get(f"{JOBS}/{job['id']}"),
        client.get(f"{JOBS}?workspace_id={tenant.workspace_id}"),
    ]
    assert [response.status_code for response in anonymous] == [401] * 3
    reader = make_tenant(role="READ_ONLY", tenant=tenant)
    assert post(client, reader, ("a.txt", b"Agent: hello"), name="B").status_code == 403
    assert get(client, reader, f"{JOBS}/{job['id']}")["id"] == job["id"]
