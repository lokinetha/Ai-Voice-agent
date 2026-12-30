"""
Pydantic Request Schemas for Knowledge Presentation Layer.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, Field, StringConstraints

from knowledge.domain.value_objects.retrieval_policy import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
)

# PostgreSQL text cannot store NUL characters.
Text = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]


class CreateKnowledgeBaseRequest(BaseModel):
    """HTTP Request schema for creating a new KnowledgeBase."""

    workspace_id: Text = Field(..., description="Owning Workspace ID", examples=["ws-100"])
    name: Text = Field(..., max_length=255, description="KnowledgeBase name", examples=["Sales Product SOPs"])
    description: Text = Field(default="", description="Description of knowledge base content")
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=100, description="Top-K vector results retrieval count")
    similarity_threshold: float = Field(
        default=DEFAULT_SIMILARITY_THRESHOLD, ge=0.0, le=1.0, description="Minimum similarity score"
    )
    strategy: str = Field(default="hybrid", description="Retrieval strategy (dense, sparse, hybrid)")


class UploadDocumentRequest(BaseModel):
    """HTTP Request schema for registering document metadata in KnowledgeBase."""

    file_name: Text = Field(..., max_length=255, description="Original filename", examples=["SOP_Handling_Objections.pdf"])
    file_type: Text = Field(..., max_length=50, description="File extension", examples=["pdf"])
    size_bytes: int = Field(..., ge=0, le=2**31 - 1, description="File size in bytes", examples=[1048576])
    source_url: Text | None = Field(default=None, max_length=1024, description="Optional original URL")
    tags: dict[str, Any] | None = Field(default=None, description="Optional key-value metadata tags")


class QueryKnowledgeBaseRequest(BaseModel):
    """HTTP Request schema for finding passages that answer a question."""

    query: str = Field(..., min_length=1, max_length=2000, description="Question in any language")
    top_k: int | None = Field(
        default=None, ge=1, le=100, description="Maximum results; defaults to the KnowledgeBase's"
    )


class SearchMetadataRequest(BaseModel):
    """HTTP Request schema for searching documents by metadata tags."""

    file_type: str | None = Field(default=None, description="Filter by file extension")
    tag_key: str | None = Field(default=None, description="Filter tag key")
    tag_value: Any | None = Field(default=None, description="Filter tag value")
