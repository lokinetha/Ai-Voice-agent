"""
Pydantic Request Schemas for Identity Presentation Layer.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, EmailStr, Field, StringConstraints

NewPassword = Annotated[str, StringConstraints(min_length=10, max_length=128)]

# Control characters are refused because PostgreSQL cannot store NUL in text.
DisplayName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]


class SignupRequest(BaseModel):
    """HTTP Request schema for creating an organization together with its owner."""

    email: EmailStr = Field(..., description="Owner's email address", examples=["owner@acme.com"])
    password: NewPassword = Field(..., description="Owner's password", examples=["Correct-Horse-7"])
    organization_name: DisplayName = Field(..., description="Organization name", examples=["Acme"])
    workspace_name: DisplayName = Field(default="Main", description="Name of the first workspace")


class RegisterUserRequest(BaseModel):
    """HTTP Request schema for adding a colleague to the caller's organization."""

    email: EmailStr = Field(..., description="User valid email address", examples=["user@enterprise.com"])
    password: NewPassword = Field(..., description="User plain text password", examples=["SecureP@ss123"])
    role: str = Field(
        default="MEMBER",
        description="OWNER, ORG_ADMIN, ADMIN, WORKSPACE_MANAGER, AGENT_DEVELOPER, MEMBER, ANALYST or "
        "READ_ONLY; not higher than the caller's own role",
        examples=["MEMBER"],
    )


class AuthenticateUserRequest(BaseModel):
    """HTTP Request schema for authenticating user credentials."""

    email: EmailStr = Field(..., description="Registered user email", examples=["user@enterprise.com"])
    password: str = Field(
        ..., min_length=1, max_length=128, description="User plain text password", examples=["SecureP@ss123"]
    )


class RefreshTokenRequest(BaseModel):
    """HTTP Request schema for refreshing JWT access tokens."""

    refresh_token: str = Field(..., description="Valid JWT refresh token", examples=["eyJhbGciOiJIUzI1Ni..."])
