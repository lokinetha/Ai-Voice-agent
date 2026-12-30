"""
Pydantic Response Schemas for Cloning Presentation Layer.
"""

from __future__ import annotations

from datetime import datetime

from app.services.agent_blueprint import AgentBlueprint
from pydantic import BaseModel, Field

from cloning.domain.cloning_job import CloningJob, CloningStatus, SourceKind


class CloningSourceResponse(BaseModel):
    file_name: str
    kind: SourceKind


class CloningJobResponse(BaseModel):
    """HTTP Response schema representing a CloningJob."""

    id: str
    workspace_id: str
    agent_name: str
    language: str = Field(..., description="Language of the conversations, or 'auto'")
    status: CloningStatus
    progress: int = Field(..., description="Share of the work done, 0 to 100")
    sources: list[CloningSourceResponse]
    agent_id: str | None = Field(..., description="The finished agent; set when COMPLETED")
    error_message: str = Field(..., description="Why the job failed; empty otherwise")
    blueprint: AgentBlueprint | None = Field(..., description="What was learned")
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_job(cls, job: CloningJob) -> CloningJobResponse:
        return cls(
            id=job.id.value,
            workspace_id=job.workspace_id.value,
            agent_name=job.agent_name,
            language=job.language,
            status=job.status,
            progress=job.progress,
            sources=[
                CloningSourceResponse(file_name=source.file_name, kind=source.kind)
                for source in job.sources
            ],
            agent_id=job.agent_id,
            error_message=job.error_message,
            blueprint=None if job.blueprint is None else AgentBlueprint(**job.blueprint),
            created_at=job.created_at.value,
            updated_at=job.updated_at.value,
        )
