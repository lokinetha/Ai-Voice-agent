"""Unit tests for the state machine of a cloning job."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from cloning.domain import cloning_job
from cloning.domain.cloning_job import (
    CloningError,
    CloningJob,
    CloningStatus,
    ConversationSource,
    InvalidTransitionError,
    SourceKind,
)
from shared.kernel.value_objects import EntityId, Timestamp, WorkspaceId


def make_job(files: int = 2) -> CloningJob:
    return CloningJob(
        id=EntityId(),
        workspace_id=WorkspaceId(),
        agent_name="Front desk",
        language="auto",
        sources=[ConversationSource(f"{n}.wav", f"key/{n}", SourceKind.AUDIO) for n in range(files)],
        created_at=Timestamp(datetime(2026, 1, 1, tzinfo=UTC)),
    )


def transcribe(job: CloningJob, *texts: str) -> CloningJob:
    job.start_transcribing()
    for index, text in enumerate(texts):
        job.begin_transcript(index)
        job.add_transcript(index, text)
    return job


def test_every_step_of_a_successful_job():
    job = make_job()
    seen = [(job.status, job.progress)]
    job.start_transcribing()
    for index in (0, 1):
        assert job.pending_source == index
        job.begin_transcript(index)
        job.add_transcript(index, f"text {index}")
        seen.append((job.status, job.progress))
    assert job.transcripts == ("text 0", "text 1")
    job.start_analysis()
    job.report_analysis(0.5)
    seen.append((job.status, job.progress))
    job.start_building({"persona_name": "Priya"})
    seen.append((job.status, job.progress))
    job.complete("agent-1")
    seen.append((job.status, job.progress))

    assert [status.value for status, _ in seen] == [
        "QUEUED", "TRANSCRIBING", "TRANSCRIBING", "ANALYZING", "BUILDING", "COMPLETED",
    ]
    assert [progress for _, progress in seen] == [0, 30, 55, 72, 90, 100]
    assert job.agent_id == "agent-1"
    assert job.updated_at.value > job.created_at.value


@pytest.mark.parametrize("ending", ["complete", "fail"])
def test_transcripts_are_discarded_at_the_end(ending):
    job = transcribe(make_job(1), "secret")
    job.start_analysis()
    job.start_building({})
    getattr(job, ending)("x")
    assert job.sources[0].transcript is None
    assert job.is_finished


def test_steps_cannot_be_skipped_or_repeated():
    job = make_job()
    with pytest.raises(InvalidTransitionError):
        job.begin_transcript(0)
    with pytest.raises(InvalidTransitionError):
        job.start_building({})
    with pytest.raises(InvalidTransitionError):
        job.complete("agent-1")
    job.start_transcribing()
    with pytest.raises(InvalidTransitionError):
        job.start_transcribing()
    with pytest.raises(InvalidTransitionError):
        job.start_analysis()
    assert job.status is CloningStatus.TRANSCRIBING


def test_a_finished_job_is_final():
    job = make_job()
    job.fail("No luck")
    assert (job.status, job.error_message) == (CloningStatus.FAILED, "No luck")
    for step in (lambda: job.fail("again"), job.start_transcribing, lambda: job.complete("a")):
        with pytest.raises(InvalidTransitionError):
            step()
    assert job.error_message == "No luck"


def test_a_file_is_not_tried_forever():
    job = make_job()
    job.start_transcribing()
    for _ in range(3):
        job.begin_transcript(0)
    with pytest.raises(CloningError, match=r"'0\.wav' could not be processed"):
        job.begin_transcript(0)


def test_silent_files_are_skipped_unless_all_are_silent():
    job = transcribe(make_job(), "", "hello")
    job.start_analysis()
    assert job.transcripts == ("hello",)
    with pytest.raises(CloningError, match="Nobody speaks"):
        transcribe(make_job(), "", "").start_analysis()


def test_total_length_is_limited(monkeypatch):
    monkeypatch.setattr(cloning_job, "MAX_TRANSCRIPT_CHARS", 10)
    with pytest.raises(CloningError, match="too long together"):
        transcribe(make_job(), "12345", "123456")
