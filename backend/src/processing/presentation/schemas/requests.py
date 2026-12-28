"""
Pydantic Request Schemas for Processing Presentation Layer.
"""

from __future__ import annotations

from typing import Annotated, Self

from pydantic import BaseModel, Field, StringConstraints, model_validator

# PostgreSQL text cannot store NUL characters.
Text = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]

# Longer passages exceed the embedding model's input limit and would be cut off silently.
MAX_CHUNK_SIZE = 2000


class ChunkingOptions(BaseModel):
    """How text is divided into chunks."""

    chunk_size: int = Field(
        default=500, ge=50, le=MAX_CHUNK_SIZE, description="Maximum chunk size in characters"
    )
    chunk_overlap: int = Field(
        default=50, ge=0, description="Overlap in characters, at most half of the chunk size"
    )

    @model_validator(mode="after")
    def _limit_overlap(self) -> Self:
        # Overlap repeats text: close to the chunk size, it multiplies the text many times over.
        if self.chunk_overlap > self.chunk_size // 2:
            raise ValueError("chunk_overlap must be at most half of chunk_size")
        return self


class ProcessDocumentRequest(ChunkingOptions):
    """HTTP Request schema for processing the stored file of a document again."""

    workspace_id: Text = Field(..., description="Workspace ID")
    document_id: Text = Field(..., description="Document ID")


class ChunkDocumentRequest(ChunkingOptions):
    """HTTP Request schema for chunking text."""

    text: str = Field(..., max_length=1_000_000, description="Text content to segment into chunks")
    strategy_type: str = Field(default="FIXED_SIZE", description="Strategy type")


class GenerateEmbeddingsRequest(BaseModel):
    """HTTP Request schema for generating vector embeddings with the configured model."""

    texts: list[Annotated[str, StringConstraints(min_length=1, max_length=MAX_CHUNK_SIZE)]] = Field(
        ..., max_length=100, description="List of text strings to embed"
    )


class AnalyzeConversationRequest(BaseModel):
    """HTTP Request schema for analyzing a completed conversation."""

    workspace_id: Text = Field(..., description="Workspace ID")
    conversation_id: Text = Field(..., description="Conversation ID")


class MessageTurnRequest(BaseModel):
    """One message of a transcript."""

    id: str = Field(default="", description="Optional message ID, returned with the findings")
    role: str = Field(..., max_length=50, description="CUSTOMER or AGENT")
    content: str = Field(..., max_length=10_000, description="What was said")


class DetectBehaviorPatternsRequest(BaseModel):
    """HTTP Request schema for detecting patterns in message turns."""

    messages: list[MessageTurnRequest] = Field(
        ..., max_length=500, description="Transcript in order"
    )
    conversation_id: Text = Field(default="", description="Optional conversation ID reference")
