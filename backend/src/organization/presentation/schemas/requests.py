"""
Pydantic Request Schemas for Organization Presentation Layer.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints


class CreateWorkspaceRequest(BaseModel):
    """HTTP Request schema for creating a new Workspace within Organization."""

    # Control characters are refused because PostgreSQL cannot store NUL in text.
    workspace_name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$"
        ),
    ] = Field(..., description="Name for new workspace", examples=["Sales Outbound"])


class ChangePlanRequest(BaseModel):
    """HTTP Request schema for changing Organization subscription plan tier."""

    target_plan_tier: str = Field(..., description="Target plan tier (FREE, PRO, ENTERPRISE)", examples=["PRO"])
