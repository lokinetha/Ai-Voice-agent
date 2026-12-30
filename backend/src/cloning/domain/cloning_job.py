"""
CloningJob Aggregate Root: one attempt to build an agent from recorded conversations.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any

from shared.kernel.aggregate_root import AggregateRoot
from shared.kernel.value_objects import EntityId, Timestamp, WorkspaceId

# About 80 hours of speech; bounds what one job may store and spend on the language model.
MAX_TRANSCRIPT_CHARS = 2_000_000
# A recording that takes the whole process down (out of memory, a crashing codec) would
# otherwise do so again after every restart.
MAX_TRANSCRIPTION_ATTEMPTS = 3

_TRANSCRIBED = 55
_ANALYZED = 90


class CloningError(Exception):
    """The job cannot succeed; the message is shown to the user."""


class InvalidTransitionError(Exception):
    """A step was attempted in a state that does not allow it."""


class CloningStatus(StrEnum):
    """Lifecycle of a job; the order is the order of the steps."""

    QUEUED = "QUEUED"
    TRANSCRIBING = "TRANSCRIBING"
    ANALYZING = "ANALYZING"
    BUILDING = "BUILDING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


FINISHED = frozenset({CloningStatus.COMPLETED, CloningStatus.FAILED})


class SourceKind(StrEnum):
    AUDIO = "audio"
    TEXT = "text"


@dataclass(frozen=True)
class ConversationSource:
    """An uploaded file; ``transcript`` is None until its text has been extracted."""

    file_name: str
    storage_key: str
    kind: SourceKind
    transcript: str | None = None
    attempts: int = 0


class CloningJob(AggregateRoot[EntityId]):
    """Guards the order of the steps, so that an interrupted job can continue where it stopped.

    QUEUED -> TRANSCRIBING -> ANALYZING -> BUILDING -> COMPLETED, and FAILED from any of them.
    """

    def __init__(
        self,
        id: EntityId,
        workspace_id: WorkspaceId,
        agent_name: str,
        language: str,
        sources: Sequence[ConversationSource],
        status: CloningStatus = CloningStatus.QUEUED,
        progress: int = 0,
        blueprint: dict[str, Any] | None = None,
        agent_id: str | None = None,
        error_message: str = "",
        created_at: Timestamp | None = None,
        updated_at: Timestamp | None = None,
    ) -> None:
        super().__init__(id=id, created_at=created_at)
        self._workspace_id = workspace_id
        self._agent_name = agent_name
        self._language = language
        self._sources = list(sources)
        self._status = status
        self._progress = progress
        self._blueprint = blueprint
        self._agent_id = agent_id
        self._error_message = error_message
        self._updated_at = updated_at or self.created_at

    # ── Properties ────────────────────────────────────────────────────────

    @property
    def workspace_id(self) -> WorkspaceId:
        return self._workspace_id

    @property
    def agent_name(self) -> str:
        return self._agent_name

    @property
    def language(self) -> str:
        """Language of the conversations: a locale, or 'auto' to detect it."""
        return self._language

    @property
    def sources(self) -> tuple[ConversationSource, ...]:
        return tuple(self._sources)

    @property
    def status(self) -> CloningStatus:
        return self._status

    @property
    def progress(self) -> int:
        """Share of the work done, in percent."""
        return self._progress

    @property
    def blueprint(self) -> dict[str, Any] | None:
        return self._blueprint

    @property
    def agent_id(self) -> str | None:
        return self._agent_id

    @property
    def error_message(self) -> str:
        return self._error_message

    @property
    def updated_at(self) -> Timestamp:
        return self._updated_at

    @property
    def is_finished(self) -> bool:
        return self._status in FINISHED

    @property
    def transcripts(self) -> tuple[str, ...]:
        """Texts of the conversations extracted so far; files without speech are left out."""
        return tuple(s.transcript for s in self._sources if s.transcript)

    @property
    def pending_source(self) -> int | None:
        """Position of the next file whose text is still missing."""
        for index, source in enumerate(self._sources):
            if source.transcript is None:
                return index
        return None

    # ── Steps ─────────────────────────────────────────────────────────────

    def start_transcribing(self) -> None:
        self._advance(CloningStatus.QUEUED, CloningStatus.TRANSCRIBING, 5)

    def begin_transcript(self, index: int) -> None:
        """Count an attempt at a file; must be saved before the work starts."""
        self._require(CloningStatus.TRANSCRIBING)
        source = self._sources[index]
        if source.attempts >= MAX_TRANSCRIPTION_ATTEMPTS:
            raise CloningError(f"'{source.file_name}' could not be processed. Leave it out.")
        self._sources[index] = replace(source, attempts=source.attempts + 1)
        self._touch()

    def add_transcript(self, index: int, text: str) -> None:
        """Record the text of a file; it is empty when nobody speaks in it."""
        self._require(CloningStatus.TRANSCRIBING)
        if sum(map(len, self.transcripts)) + len(text) > MAX_TRANSCRIPT_CHARS:
            raise CloningError(
                "The conversations are too long together. Use fewer files: 10 to 20 typical "
                "conversations are enough."
            )
        self._sources[index] = replace(self._sources[index], transcript=text)
        done = sum(source.transcript is not None for source in self._sources)
        self._progress = 5 + (_TRANSCRIBED - 5) * done // len(self._sources)
        self._touch()

    def start_analysis(self) -> None:
        if self.pending_source is not None:
            raise InvalidTransitionError("Not all files have been transcribed")
        if not self.transcripts:
            raise CloningError("Nobody speaks in these files, so there is nothing to learn from.")
        self._advance(CloningStatus.TRANSCRIBING, CloningStatus.ANALYZING, _TRANSCRIBED)

    def report_analysis(self, share: float) -> None:
        """Record which share of the analysis is done."""
        self._require(CloningStatus.ANALYZING)
        self._progress = _TRANSCRIBED + int((_ANALYZED - _TRANSCRIBED) * share)
        self._touch()

    def start_building(self, blueprint: dict[str, Any]) -> None:
        self._advance(CloningStatus.ANALYZING, CloningStatus.BUILDING, _ANALYZED)
        self._blueprint = blueprint

    def complete(self, agent_id: str) -> None:
        self._advance(CloningStatus.BUILDING, CloningStatus.COMPLETED, 100)
        self._agent_id = agent_id
        self._discard_transcripts()

    def fail(self, message: str) -> None:
        if self.is_finished:
            raise InvalidTransitionError(f"A job that is {self._status} cannot fail")
        self._status = CloningStatus.FAILED
        self._error_message = message
        self._discard_transcripts()
        self._touch()

    def _advance(self, origin: CloningStatus, target: CloningStatus, progress: int) -> None:
        self._require(origin)
        self._status = target
        self._progress = progress
        self._touch()

    def _require(self, status: CloningStatus) -> None:
        if self._status is not status:
            raise InvalidTransitionError(f"The job is {self._status}, not {status}")

    def _discard_transcripts(self) -> None:
        """What customers said is only kept for as long as the job needs it."""
        self._sources = [replace(source, transcript=None) for source in self._sources]

    def _touch(self) -> None:
        self._updated_at = Timestamp.now()
