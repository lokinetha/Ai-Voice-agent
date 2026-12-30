"""
Shared HTTP building blocks for every bounded context's presentation layer.

Controllers depend only on this module. The concrete database, handler registry and
access-control implementation are attached to ``app.state`` by the composition root
(``app.main``), so presentation code never imports infrastructure.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.requests import HTTPConnection

from shared.kernel.result import Error

_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login or /auth/signup")

READ_ONLY_ROLES = frozenset({"READ_ONLY", "ANALYST"})
ADMIN_ROLES = frozenset({"SUPER_ADMIN", "ORG_ADMIN", "ADMIN", "OWNER"})

_STATUS_BY_CODE = {
    "VALIDATION_ERROR": status.HTTP_400_BAD_REQUEST,
    "INVALID_INPUT": status.HTTP_400_BAD_REQUEST,
    "INVALID_AUDIO": status.HTTP_400_BAD_REQUEST,
    "INVALID_CREDENTIALS": status.HTTP_401_UNAUTHORIZED,
    "UNAUTHORIZED": status.HTTP_401_UNAUTHORIZED,
    "PLAN_LIMIT_EXCEEDED": status.HTTP_403_FORBIDDEN,
    "FORBIDDEN": status.HTTP_403_FORBIDDEN,
    "NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "AGENT_NOT_FOUND": status.HTTP_404_NOT_FOUND,
    "CONFLICT": status.HTTP_409_CONFLICT,
    "PROMPT_NOT_PUBLISHED": status.HTTP_409_CONFLICT,
    "PRECONDITION_FAILED": status.HTTP_412_PRECONDITION_FAILED,
    "PAYLOAD_TOO_LARGE": status.HTTP_413_CONTENT_TOO_LARGE,
    "UNSUPPORTED_MEDIA_TYPE": status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    "INVALID_STATE": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "INVARIANT_VIOLATION": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "UNSUPPORTED_LANGUAGE": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "STT_EMPTY_TRANSCRIPT": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "RATE_LIMITED": status.HTTP_429_TOO_MANY_REQUESTS,
    "STT_FAILURE": status.HTTP_502_BAD_GATEWAY,
    "TTS_FAILURE": status.HTTP_502_BAD_GATEWAY,
    "AGENT_RUNTIME_FAILURE": status.HTTP_502_BAD_GATEWAY,
    "LLM_PROVIDER_ERROR": status.HTTP_502_BAD_GATEWAY,
    "VECTOR_STORE_UNAVAILABLE": status.HTTP_503_SERVICE_UNAVAILABLE,
    "LLM_TIMEOUT": status.HTTP_504_GATEWAY_TIMEOUT,
}


def to_http_exception(error: Error) -> HTTPException:
    """Map a domain ``Error`` onto an HTTP error with a uniform JSON body."""
    return HTTPException(
        status_code=_STATUS_BY_CODE.get(error.code, status.HTTP_500_INTERNAL_SERVER_ERROR),
        detail={"code": error.code, "message": error.message, "details": error.details},
    )


def http_error(code: str, message: str) -> HTTPException:
    """Shorthand for raising a domain-coded HTTP error from presentation code."""
    return to_http_exception(Error(code, message))


# ── Dependency injection ──────────────────────────────────────────────────────


async def get_session(connection: HTTPConnection) -> AsyncIterator[Any]:
    """Yield the single database session shared by everything in one request."""
    async with connection.app.state.database.session() as session:
        yield session


def inject[T](handler_type: type[T]) -> Callable[..., T]:
    """Resolve an application handler from the registry.

    Usage: ``handler: CreateAgentHandler = Depends(inject(CreateAgentHandler))``.
    (A bare ``Depends()`` makes FastAPI parse the handler constructor as request
    parameters, which fails at import time.)
    """

    def provide(connection: HTTPConnection, session: Any = Depends(get_session)) -> T:
        return connection.app.state.registry.resolve(handler_type, session)

    return provide


# ── Authentication ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class CurrentUser:
    """Authenticated caller, re-read from the database on every request."""

    user_id: str
    tenant_id: str
    email: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role in ADMIN_ROLES

    @property
    def is_read_only(self) -> bool:
        return self.role in READ_ONLY_ROLES


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: Any = Depends(get_session),
) -> CurrentUser:
    """Authenticate the bearer access token."""
    user = None
    if credentials is not None:
        user = await request.app.state.authenticate(credentials.credentials, session)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"code": "UNAUTHORIZED", "message": "Missing, invalid or expired access token"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """Allow organization administrators only."""
    if not user.is_admin:
        raise http_error("FORBIDDEN", "Administrator role required")
    return user


# ── Tenant isolation ──────────────────────────────────────────────────────────


class Resource(StrEnum):
    """Workspace-owned resources; values are the owning table names."""

    AGENT = "agents"
    PLAYBOOK = "playbooks"
    PROMPT = "prompts"
    KNOWLEDGE_BASE = "knowledge_bases"
    CONVERSATION = "conversations"
    VOICE_SESSION = "voice_sessions"
    PROCESSING_JOB = "processing_jobs"
    ANALYSIS = "conversation_analyses"
    CLONING_JOB = "cloning_jobs"


class AccessControl(Protocol):
    """Tenant isolation checks bound to the current caller.

    A resource in another tenant is reported exactly like a missing one (404), so
    callers cannot probe for the existence of other tenants' data.
    """

    @property
    def user(self) -> CurrentUser: ...

    async def require_workspace(self, workspace_id: str) -> str:
        """Return ``workspace_id`` if the caller's organization owns it, else raise 404."""
        ...

    async def require(self, resource: Resource, resource_id: str) -> str:
        """Return the owning workspace id if the caller's organization owns the resource."""
        ...


async def get_read_access(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    session: Any = Depends(get_session),
) -> AccessControl:
    """Access checks for reads (including POST routes that only search)."""
    return request.app.state.access_control(user, session)


async def get_access(
    request: Request,
    access: AccessControl = Depends(get_read_access),
) -> AccessControl:
    """Access checks for any route; read-only roles are refused on mutating methods."""
    if request.method not in ("GET", "HEAD", "OPTIONS") and access.user.is_read_only:
        raise http_error("FORBIDDEN", "Your role does not allow changes")
    return access
