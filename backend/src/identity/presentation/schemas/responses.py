"""
Pydantic Response Schemas for Identity Presentation Layer.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class UserResponse(BaseModel):
    """HTTP Response schema representing a User."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(..., description="Unique UserId")
    tenant_id: str = Field(..., description="Tenant organization ID")
    email: str = Field(..., description="User email address")
    role: str = Field(..., description="User access role")
    created_at: datetime = Field(..., description="UTC creation timestamp")
    last_login: datetime | None = Field(default=None, description="UTC last login timestamp")


class TokenResponse(BaseModel):
    """HTTP Response schema for authentication token issuance."""

    model_config = ConfigDict(from_attributes=True)

    access_token: str = Field(..., description="JWT access token")
    refresh_token: str = Field(..., description="JWT refresh token")
    token_type: str = Field(default="bearer", description="Token type")
    expires_in_seconds: int = Field(..., description="Access token expiration window in seconds")
    user: UserResponse = Field(..., description="Authenticated User profile")


class WorkspaceSummary(BaseModel):
    """A workspace, as much as a client needs to select it."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(..., description="Workspace ID")
    name: str = Field(..., description="Workspace name")


class SignupResponse(TokenResponse):
    """HTTP Response schema for a completed signup: tokens plus the first workspace."""

    workspace: WorkspaceSummary = Field(..., description="Workspace created with the organization")


class SignupStatusResponse(BaseModel):
    """HTTP Response schema telling whether public signup is possible."""

    signup_open: bool = Field(..., description="Whether POST /auth/signup is currently allowed")


class OrganizationSummary(BaseModel):
    """The caller's organization."""

    id: str = Field(..., description="Organization ID")
    name: str = Field(..., description="Organization name")
    plan: str = Field(..., description="Plan tier (FREE, PRO, ENTERPRISE)")


class CurrentUserResponse(BaseModel):
    """HTTP Response schema describing the caller and what they can work with."""

    user: UserResponse
    organization: OrganizationSummary
    workspaces: list[WorkspaceSummary]
