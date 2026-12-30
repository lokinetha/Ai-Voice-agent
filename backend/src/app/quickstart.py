"""
Quickstart: one request from "I want an agent" to an agent that can be talked to.
"""

from __future__ import annotations

from typing import Any

from agent.presentation.api.agent_controller import to_agent_response
from agent.presentation.schemas.responses import AgentResponse
from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, Field
from shared.presentation.http import (
    AccessControl,
    get_access,
    get_session,
    to_http_exception,
)

from app.services.agent_assembly import AgentAssemblyService
from app.services.agent_blueprint import (
    AgentBlueprint,
    BlueprintGoal,
    BlueprintRule,
    BlueprintStage,
)

router = APIRouter(prefix="/agents", tags=["Agent Management"])


class QuickstartRequest(BaseModel):
    """HTTP Request schema for building a published agent in one step."""

    workspace_id: str = Field(..., description="Owning Workspace ID")
    name: str = Field(..., max_length=255, description="Agent name", examples=["Support Line"])
    language: str = Field(default="en-IN", description="Spoken language code: en-IN or te-IN")
    instructions: str | None = Field(
        default=None,
        max_length=20_000,
        description="What the agent must know and do, in plain words",
    )
    blueprint: AgentBlueprint | None = Field(
        default=None, description="Full behavior; a general support agent when omitted"
    )


@router.post(
    "/quickstart",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a published, ready-to-talk Agent in one step",
)
async def quickstart_agent(
    body: QuickstartRequest,
    request: Request,
    session: Any = Depends(get_session),
    access: AccessControl = Depends(get_access),
) -> AgentResponse:
    """Build and publish playbook, prompt and agent."""
    await access.require_workspace(body.workspace_id)
    result = await AgentAssemblyService(session, request.app.state.runtime).assemble(
        workspace_id=body.workspace_id,
        name=body.name,
        blueprint=with_instructions(body.blueprint or default_blueprint(), body.instructions),
        language=body.language,
    )
    if result.is_failure:
        raise to_http_exception(result.error)
    return to_agent_response(result.value)


def default_blueprint() -> AgentBlueprint:
    """A general customer support agent."""
    return AgentBlueprint(
        persona_description="Warm, patient and to the point.",
        description="Answers customers by voice, finds out what they need and helps them.",
        goals=[
            BlueprintGoal(
                name="Understand the request",
                description="Find out what the customer needs before proposing anything.",
            ),
            BlueprintGoal(
                name="Resolve the request",
                description="Give a correct answer or agree on a clear next step.",
                priority=2,
            ),
        ],
        stages=[
            BlueprintStage(name="Greeting", description="Greet and ask how you can help."),
            BlueprintStage(name="Discovery", description="Ask short questions until it is clear."),
            BlueprintStage(name="Resolution", description="Answer or propose the next step."),
            BlueprintStage(name="Closing", description="Check that all is settled, then say goodbye."),
        ],
        rules=[
            BlueprintRule(
                name="Honesty",
                condition="you do not know something",
                action="say so and offer that a colleague follows up; "
                "never invent facts, prices or policies",
            )
        ],
    )


def with_instructions(blueprint: AgentBlueprint, instructions: str | None) -> AgentBlueprint:
    """Add the owner's own words as the first strict rule."""
    if not instructions or not instructions.strip():
        return blueprint
    rule = BlueprintRule(
        name="Business instructions (they take priority over everything else in this playbook)",
        action=instructions,
    )
    return blueprint.model_copy(update={"rules": [rule, *blueprint.rules]})
