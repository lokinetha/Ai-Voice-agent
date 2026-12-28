"""
Thin FastAPI Identity Controller.

Translates HTTP requests into Commands/Queries, dispatches to handlers,
and translates Result outputs into HTTP responses. Zero business logic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Path, Request, status
from organization.application.queries.get_organization import (
    GetOrganizationHandler,
    GetOrganizationQuery,
)
from shared.presentation.http import (
    CurrentUser,
    get_current_user,
    inject,
    require_admin,
    to_http_exception,
)

from identity.application.commands.authenticate_user import (
    AuthenticateUserCommand,
    AuthenticateUserHandler,
)
from identity.application.commands.refresh_token import (
    RefreshTokenCommand,
    RefreshTokenHandler,
)
from identity.application.commands.register_user import (
    RegisterUserCommand,
    RegisterUserHandler,
)
from identity.application.commands.signup import SignupCommand, SignupHandler
from identity.application.queries.get_signup_status import (
    GetSignupStatusHandler,
    GetSignupStatusQuery,
)
from identity.application.queries.get_user import GetUserHandler, GetUserQuery
from identity.domain.value_objects.signup_policy import SignupPolicy
from identity.presentation.api.rate_limit import FailedAttemptLimiter, begin_attempt
from identity.presentation.schemas.requests import (
    AuthenticateUserRequest,
    RefreshTokenRequest,
    RegisterUserRequest,
    SignupRequest,
)
from identity.presentation.schemas.responses import (
    CurrentUserResponse,
    OrganizationSummary,
    SignupResponse,
    SignupStatusResponse,
    TokenResponse,
    UserResponse,
    WorkspaceSummary,
)

router = APIRouter(prefix="/auth", tags=["Authentication & Identity"])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Give every running application its own rate-limit counters."""
    app.state.failed_attempts = FailedAttemptLimiter()
    yield


def get_signup_policy(request: Request) -> SignupPolicy:
    """The signup policy selected by the application settings."""
    return SignupPolicy(request.app.state.settings.signup_mode)


@router.get(
    "/signup-status",
    response_model=SignupStatusResponse,
    summary="Tell whether signup is currently possible",
)
async def signup_status(
    policy: SignupPolicy = Depends(get_signup_policy),
    handler: GetSignupStatusHandler = Depends(inject(GetSignupStatusHandler)),
) -> SignupStatusResponse:
    """Endpoint dispatching GetSignupStatusQuery."""
    result = await handler.handle(GetSignupStatusQuery(policy=policy))
    return SignupStatusResponse(signup_open=result.value)


@router.post(
    "/signup",
    response_model=SignupResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization, its first workspace and its owner",
)
async def signup(
    request: Request,
    body: SignupRequest,
    policy: SignupPolicy = Depends(get_signup_policy),
    handler: SignupHandler = Depends(inject(SignupHandler)),
) -> SignupResponse:
    """Endpoint dispatching SignupCommand."""
    attempt = begin_attempt(request, "signup", body.email)
    result = await handler.handle(
        SignupCommand(
            email=body.email,
            password=body.password,
            organization_name=body.organization_name,
            workspace_name=body.workspace_name,
            policy=policy,
        )
    )
    if result.is_failure:
        raise to_http_exception(result.error)
    attempt.succeeded()

    dto = result.value
    return SignupResponse(
        **TokenResponse.model_validate(dto.tokens).model_dump(),
        workspace=WorkspaceSummary(id=dto.workspace_id, name=dto.workspace_name),
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a colleague to your organization",
)
async def register(
    body: RegisterUserRequest,
    admin: CurrentUser = Depends(require_admin),
    handler: RegisterUserHandler = Depends(inject(RegisterUserHandler)),
) -> UserResponse:
    """Endpoint dispatching RegisterUserCommand."""
    command = RegisterUserCommand(
        tenant_id=admin.tenant_id,
        granted_by_role=admin.role,
        email=body.email,
        password=body.password,
        role=body.role,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    return UserResponse.model_validate(result.value)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate user and issue tokens",
)
async def login(
    request: Request,
    body: AuthenticateUserRequest,
    handler: AuthenticateUserHandler = Depends(inject(AuthenticateUserHandler)),
) -> TokenResponse:
    """Endpoint dispatching AuthenticateUserCommand."""
    attempt = begin_attempt(request, "login", body.email)
    result = await handler.handle(
        AuthenticateUserCommand(email=body.email, password=body.password)
    )
    if result.is_failure:
        raise to_http_exception(result.error)
    attempt.succeeded()

    return TokenResponse.model_validate(result.value)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Refresh access token using refresh token",
)
async def refresh_token(
    body: RefreshTokenRequest,
    handler: RefreshTokenHandler = Depends(inject(RefreshTokenHandler)),
) -> TokenResponse:
    """Endpoint dispatching RefreshTokenCommand."""
    result = await handler.handle(RefreshTokenCommand(refresh_token=body.refresh_token))
    if result.is_failure:
        raise to_http_exception(result.error)

    return TokenResponse.model_validate(result.value)


@router.get(
    "/me",
    response_model=CurrentUserResponse,
    summary="Describe the caller, their organization and its workspaces",
)
async def get_me(
    caller: CurrentUser = Depends(get_current_user),
    user_handler: GetUserHandler = Depends(inject(GetUserHandler)),
    organization_handler: GetOrganizationHandler = Depends(inject(GetOrganizationHandler)),
) -> CurrentUserResponse:
    """Endpoint dispatching GetUserQuery and GetOrganizationQuery for the caller."""
    user = await user_handler.handle(
        GetUserQuery(user_id=caller.user_id, tenant_id=caller.tenant_id)
    )
    if user.is_failure:
        raise to_http_exception(user.error)
    organization = await organization_handler.handle(
        GetOrganizationQuery(tenant_id=caller.tenant_id)
    )
    if organization.is_failure:
        raise to_http_exception(organization.error)

    org = organization.value
    return CurrentUserResponse(
        user=UserResponse.model_validate(user.value),
        organization=OrganizationSummary(id=org.id, name=org.name, plan=org.plan.tier),
        workspaces=[WorkspaceSummary.model_validate(w) for w in org.workspaces],
    )


@router.get(
    "/users/{user_id}",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a user of your organization",
)
async def get_user(
    user_id: Annotated[str, Path(pattern=r"^[\w-]{1,36}$")],
    caller: CurrentUser = Depends(get_current_user),
    handler: GetUserHandler = Depends(inject(GetUserHandler)),
) -> UserResponse:
    """Endpoint dispatching GetUserQuery."""
    result = await handler.handle(GetUserQuery(user_id=user_id, tenant_id=caller.tenant_id))
    if result.is_failure:
        raise to_http_exception(result.error)

    return UserResponse.model_validate(result.value)
