"""
What the cloning worker needs from the outside.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Protocol

from processing.domain.ports.object_storage_port import ObjectStoragePort
from shared.infrastructure.structured_llm import StructuredLLM
from voice.domain.ports.stt_port import STTPort

from cloning.domain.cloning_job import CloningJob


class StoreUnavailableError(Exception):
    """The database cannot be reached at the moment."""


class CloningAdapters(Protocol):
    """The process-wide adapters; looked up at every use because they are created lazily."""

    @property
    def stt(self) -> STTPort: ...

    @property
    def structured_llm(self) -> StructuredLLM: ...

    @property
    def object_storage(self) -> ObjectStoragePort: ...


class WorkerStore(Protocol):
    """Database access of the worker; every call is a transaction of its own.

    ``save`` and ``build_agent`` raise ``StoreUnavailableError`` during a database outage.
    """

    def claim_next(self) -> AbstractAsyncContextManager[CloningJob | None]:
        """Reserve the oldest unfinished job that no other process is working on.

        The reservation ends with the context, and also when the process dies. An interrupted
        job is therefore simply claimed again and continues where it was last saved.
        """
        ...

    async def save(self, job: CloningJob) -> None:
        """Store the state of a job; ``JobAlreadyFinishedError`` if the stored one is finished."""
        ...

    async def build_agent(self, job: CloningJob, language: str) -> None:
        """Create the agent from the job's blueprint and complete the stored job.

        Both happen or neither. ``CloningError`` if the agent cannot be created.
        """
        ...
