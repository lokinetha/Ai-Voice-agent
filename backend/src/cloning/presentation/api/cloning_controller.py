"""
Cloning REST API: build an agent from recordings of real conversations.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Path, Query, Request, status
from shared.presentation.http import (
    AccessControl,
    Resource,
    get_access,
    get_session,
    http_error,
    to_http_exception,
)
from starlette.datastructures import FormData, UploadFile
from voice.application.services.languages import supported_language

from cloning.application.cloning_service import CloningService
from cloning.bootstrap.dependency_injection import (
    create_cloning_service,
    create_cloning_worker,
)
from cloning.presentation.api.upload import CLONING_FORM_OPENAPI, read_form, verified_files
from cloning.presentation.schemas.responses import CloningJobResponse

_MAX_AGENT_NAME_LENGTH = 255
_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

router = APIRouter(prefix="/cloning", tags=["Agent Cloning"])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run the worker, which first continues the jobs that a restart has interrupted."""
    worker = create_cloning_worker(app.state.database, app.state.runtime)
    app.state.cloning_worker = worker
    task = asyncio.create_task(worker.run())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def get_cloning_service(request: Request, session: Any = Depends(get_session)) -> CloningService:
    return create_cloning_service(session, request.app.state.runtime)


@router.post(
    "/jobs",
    response_model=CloningJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Build an agent from recordings and transcripts",
    openapi_extra=CLONING_FORM_OPENAPI,
)
async def start_cloning(
    request: Request,
    access: AccessControl = Depends(get_access),
    session: Any = Depends(get_session),
    service: CloningService = Depends(get_cloning_service),
) -> CloningJobResponse:
    """Queue a job. Poll it until its status is COMPLETED or FAILED."""
    # Authentication opened a transaction. An upload may take minutes and must not keep a
    # database connection busy for so long.
    await session.commit()
    async with read_form(request, request.app.state.settings.max_upload_bytes) as form:
        workspace_id = await access.require_workspace(_workspace_id(form))
        result = await service.start(
            workspace_id=workspace_id,
            agent_name=_agent_name(form),
            language=_language(form),
            files=verified_files(_files(form)),
        )
    if result.is_failure:
        raise to_http_exception(result.error)
    request.app.state.cloning_worker.wake()
    return CloningJobResponse.from_job(result.value)


@router.get("/jobs", response_model=list[CloningJobResponse], summary="List the latest jobs")
async def list_cloning_jobs(
    workspace_id: Annotated[str, Query(pattern=_ID_PATTERN)],
    access: AccessControl = Depends(get_access),
    service: CloningService = Depends(get_cloning_service),
) -> list[CloningJobResponse]:
    """Return the workspace's jobs, newest first."""
    await access.require_workspace(workspace_id)
    return [
        CloningJobResponse.from_job(job) for job in await service.list_for_workspace(workspace_id)
    ]


@router.get("/jobs/{job_id}", response_model=CloningJobResponse, summary="Get a job")
async def get_cloning_job(
    job_id: Annotated[str, Path(pattern=_ID_PATTERN)],
    access: AccessControl = Depends(get_access),
    service: CloningService = Depends(get_cloning_service),
) -> CloningJobResponse:
    """Return status, progress and, once finished, the agent or the reason of the failure."""
    await access.require(Resource.CLONING_JOB, job_id)
    result = await service.get(job_id)
    if result.is_failure:
        raise to_http_exception(result.error)
    return CloningJobResponse.from_job(result.value)


# ── Form fields ───────────────────────────────────────────────────────────────


def _text_field(form: FormData, name: str) -> str:
    value = form.get(name)
    return value.strip() if isinstance(value, str) else ""


def _workspace_id(form: FormData) -> str:
    value = _text_field(form, "workspace_id")
    if not re.fullmatch(_ID_PATTERN, value):
        raise http_error("INVALID_INPUT", "The field 'workspace_id' is missing or invalid")
    return value


def _agent_name(form: FormData) -> str:
    name = _text_field(form, "agent_name")
    if not 0 < len(name) <= _MAX_AGENT_NAME_LENGTH or re.search(r"[\x00-\x1f\x7f]", name):
        raise http_error(
            "INVALID_INPUT", f"The agent needs a name of 1 to {_MAX_AGENT_NAME_LENGTH} characters"
        )
    return name


def _language(form: FormData) -> str:
    language = supported_language(_text_field(form, "language"))
    if language is None:
        raise http_error("UNSUPPORTED_LANGUAGE", "This language is not supported")
    return language


def _files(form: FormData) -> list[UploadFile]:
    files = [value for value in form.getlist("files") if isinstance(value, UploadFile)]
    if not files:
        raise http_error("INVALID_INPUT", "Add at least one recording or transcript as 'files'")
    return files
