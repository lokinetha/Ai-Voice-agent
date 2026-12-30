"""
Thin FastAPI Organization Controller.

Translates HTTP requests into Commands/Queries, dispatches to handlers,
and translates Result outputs into HTTP responses. Zero business logic.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from shared.presentation.http import (
    CurrentUser,
    get_current_user,
    inject,
    require_admin,
    to_http_exception,
)

from organization.application.commands.change_plan import (
    ChangePlanCommand,
    ChangePlanHandler,
)
from organization.application.commands.create_workspace import (
    CreateWorkspaceCommand,
    CreateWorkspaceHandler,
)
from organization.application.dto.organization_dto import (
    OrganizationDTO,
)
from organization.application.queries.get_organization import (
    GetOrganizationHandler,
    GetOrganizationQuery,
)
from organization.application.queries.get_workspaces import (
    GetWorkspacesHandler,
    GetWorkspacesQuery,
)
from organization.presentation.schemas.requests import (
    ChangePlanRequest,
    CreateWorkspaceRequest,
)
from organization.presentation.schemas.responses import (
    OrganizationResponse,
    PlanResponse,
    WorkspaceResponse,
)

router = APIRouter(prefix="/org", tags=["Organization Management"])


def _to_org_response(dto: OrganizationDTO) -> OrganizationResponse:
    return OrganizationResponse(
        id=dto.id,
        tenant_id=dto.tenant_id,
        name=dto.name,
        plan=PlanResponse(
            tier=dto.plan.tier,
            max_agents=dto.plan.max_agents,
            max_minutes_per_month=dto.plan.max_minutes_per_month,
            max_kb_documents=dto.plan.max_kb_documents,
            max_workspaces=dto.plan.max_workspaces,
            price_cents=dto.plan.price_cents,
            currency=dto.plan.currency,
        ),
        billing_email=dto.billing_email,
        workspaces=[
            WorkspaceResponse(
                id=w.id, name=w.name, status=w.status, created_at=w.created_at
            )
            for w in dto.workspaces
        ],
        created_at=dto.created_at,
    )


@router.get(
    "/me",
    response_model=OrganizationResponse,
    status_code=status.HTTP_200_OK,
    summary="Get active tenant Organization details",
)
async def get_organization(
    user: CurrentUser = Depends(get_current_user),
    handler: GetOrganizationHandler = Depends(inject(GetOrganizationHandler)),
) -> OrganizationResponse:
    """Endpoint dispatching GetOrganizationQuery."""
    query = GetOrganizationQuery(tenant_id=user.tenant_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_org_response(result.value)


@router.post(
    "/workspaces",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new Workspace within Organization",
)
async def create_workspace(
    request: CreateWorkspaceRequest,
    user: CurrentUser = Depends(require_admin),
    handler: CreateWorkspaceHandler = Depends(inject(CreateWorkspaceHandler)),
) -> WorkspaceResponse:
    """Endpoint dispatching CreateWorkspaceCommand."""
    command = CreateWorkspaceCommand(
        tenant_id=user.tenant_id,
        workspace_name=request.workspace_name,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    ws_dto = result.value
    return WorkspaceResponse(
        id=ws_dto.id,
        name=ws_dto.name,
        status=ws_dto.status,
        created_at=ws_dto.created_at,
    )


@router.get(
    "/workspaces",
    response_model=list[WorkspaceResponse],
    status_code=status.HTTP_200_OK,
    summary="List all Workspaces for Organization",
)
async def get_workspaces(
    user: CurrentUser = Depends(get_current_user),
    handler: GetWorkspacesHandler = Depends(inject(GetWorkspacesHandler)),
) -> list[WorkspaceResponse]:
    """Endpoint dispatching GetWorkspacesQuery."""
    query = GetWorkspacesQuery(tenant_id=user.tenant_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)

    return [
        WorkspaceResponse(
            id=w.id, name=w.name, status=w.status, created_at=w.created_at
        )
        for w in result.value
    ]


@router.post(
    "/plan",
    response_model=OrganizationResponse,
    status_code=status.HTTP_200_OK,
    summary="Change Organization subscription plan",
)
async def change_plan(
    request: ChangePlanRequest,
    user: CurrentUser = Depends(require_admin),
    handler: ChangePlanHandler = Depends(inject(ChangePlanHandler)),
) -> OrganizationResponse:
    """Endpoint dispatching ChangePlanCommand."""
    command = ChangePlanCommand(
        tenant_id=user.tenant_id,
        target_plan_tier=request.target_plan_tier,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_org_response(result.value)
