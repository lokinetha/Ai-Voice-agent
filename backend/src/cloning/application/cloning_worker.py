"""
CloningWorker: turns queued jobs into agents, one at a time.
"""

from __future__ import annotations

import asyncio
import logging

from shared.config.settings import settings
from voice.application.services.languages import AUTO, supported_language
from voice.application.services.provider_errors import to_stt_error
from voice.domain.value_objects.audio_chunk import AudioChunk
from voice.domain.value_objects.audio_format import AudioFormat

from cloning.application.blueprint_extractor import BlueprintExtractor
from cloning.application.ports import CloningAdapters, StoreUnavailableError, WorkerStore
from cloning.application.source_files import bucket_of, delete_files
from cloning.domain.cloning_job import (
    CloningError,
    CloningJob,
    CloningStatus,
    ConversationSource,
    SourceKind,
)
from cloning.domain.cloning_job_repository import JobAlreadyFinishedError
from cloning.domain.personal_data import redact
from cloning.domain.transcript_text import decode_text, is_mostly_telugu

logger = logging.getLogger(__name__)

# New jobs wake the worker. This is for jobs left behind by another process or a lost database.
POLL_SECONDS = 30.0


class CloningWorker:
    """Background task of the application."""

    def __init__(self, store: WorkerStore, adapters: CloningAdapters) -> None:
        self._store = store
        self._adapters = adapters
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Announce a new job."""
        self._wake.set()

    async def run(self) -> None:
        """Process jobs until cancelled; jobs that were interrupted come first."""
        while True:
            self._wake.clear()
            try:
                while await self._process_next():
                    pass
            except Exception:
                logger.exception("Cloning is interrupted; trying again in %s s", POLL_SECONDS)
            try:
                await asyncio.wait_for(self._wake.wait(), POLL_SECONDS)
            except TimeoutError:
                pass

    async def _process_next(self) -> bool:
        async with self._store.claim_next() as job:
            if job is None:
                return False
            logger.info("Cloning job %s: working on it (%s)", job.id, job.status)
            try:
                await self._process(job)
            except JobAlreadyFinishedError:
                logger.warning("Cloning job %s was finished by another process", job.id)
            except CloningError as exc:
                await self._fail(job, str(exc))
            except StoreUnavailableError:
                raise  # Not the job's fault: ``run`` continues it later from the last saved step.
            except Exception:
                logger.exception("Cloning job %s failed", job.id)
                await self._fail(job, "Something went wrong on our side. Please try again.")
            return True

    async def _process(self, job: CloningJob) -> None:
        """Do the remaining steps. Every result is saved before the next step starts."""
        if job.status is CloningStatus.QUEUED:
            job.start_transcribing()
        if job.status is CloningStatus.TRANSCRIBING:
            while (index := job.pending_source) is not None:
                job.begin_transcript(index)
                await self._store.save(job)
                text = await self._read(job, job.sources[index])
                job.add_transcript(index, await asyncio.to_thread(redact, text))
                await self._store.save(job)
            job.start_analysis()
            await self._store.save(job)

        # Recordings are personal data. This comes before the job can finish, so that a restart
        # at any point cannot leave them behind.
        await self._delete_files(job)

        if job.status is CloningStatus.ANALYZING:

            async def report(share: float) -> None:
                job.report_analysis(share)
                await self._store.save(job)

            extractor = BlueprintExtractor(self._adapters.structured_llm)
            blueprint = await extractor.extract(job.transcripts, report)
            job.start_building(blueprint.model_dump())
            await self._store.save(job)

        await self._store.build_agent(job, _agent_language(job))
        logger.info("Cloning job %s: completed", job.id)

    async def _fail(self, job: CloningJob, message: str) -> None:
        await self._delete_files(job)
        job.fail(message)
        try:
            await self._store.save(job)
        except JobAlreadyFinishedError:
            logger.warning("Cloning job %s was finished by another process", job.id)

    async def _read(self, job: CloningJob, source: ConversationSource) -> str:
        """Return the text of an uploaded file."""
        content = await self._adapters.object_storage.fetch_object(
            bucket_of(job.workspace_id), source.storage_key
        )
        if source.kind is SourceKind.TEXT:
            return await asyncio.to_thread(decode_text, content)
        try:
            # Limited only by the longest recording the adapter accepts (one hour).
            result = await self._adapters.stt.transcribe_detailed(
                AudioChunk(payload=content), AudioFormat(), language=job.language
            )
        except Exception as exc:
            raise CloningError(f"'{source.file_name}': {to_stt_error(exc).message}") from exc
        return result.text.strip()

    async def _delete_files(self, job: CloningJob) -> None:
        await delete_files(self._adapters.object_storage, job.workspace_id, job.sources)


def _agent_language(job: CloningJob) -> str:
    """Return the language the agent speaks first: the one used in the conversations."""
    if job.language != AUTO:
        return job.language
    spoken = "te" if is_mostly_telugu("\n".join(job.transcripts)) else "en"
    return supported_language(spoken) or settings.default_language
