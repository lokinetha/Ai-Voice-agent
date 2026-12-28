"""
Pydantic Request Schemas for Playbook Presentation Layer.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

MAX_ITEMS = 100
TONES = "PROFESSIONAL, FRIENDLY, EMPATHETIC, ASSERTIVE or CASUAL"
FORMALITIES = "FORMAL, SEMI_FORMAL or INFORMAL"
PACINGS = "SLOW, MODERATE or FAST"


class GoalRequest(BaseModel):
    name: str = Field(..., max_length=255)
    description: str = ""
    priority: int = Field(default=1, ge=1, le=1000, description="1 is most important")
    is_mandatory: bool = True


class StageRequest(BaseModel):
    name: str = Field(..., max_length=255)
    order: int = Field(default=1, ge=1, le=1000)
    description: str = ""
    goals: list[GoalRequest] = Field(default_factory=list, max_length=MAX_ITEMS)


class TransitionRequest(BaseModel):
    from_stage: str = Field(..., description="Name of the stage the conversation leaves")
    to_stage: str = Field(..., description="Name of the stage the conversation enters")
    condition: str = Field(default="", description="When the transition happens")


class RuleRequest(BaseModel):
    name: str = Field(..., max_length=255)
    condition: str = Field(default="", description="When the rule applies; empty means always")
    action: str
    is_strict: bool = True


class ObjectionRequest(BaseModel):
    trigger_phrase: str
    objection_category: str = Field(default="GENERAL", max_length=100)
    response_strategy: str
    recommended_response: str = ""


class ExampleRequest(BaseModel):
    scenario: str
    user_input: str
    ideal_response: str
    explanation: str = ""


class PlaybookContentRequest(BaseModel):
    """Playbook content shared by create and update; an omitted list stays unchanged."""

    goals: list[GoalRequest] | None = Field(default=None, max_length=MAX_ITEMS)
    stages: list[StageRequest] | None = Field(default=None, max_length=MAX_ITEMS)
    transitions: list[TransitionRequest] | None = Field(default=None, max_length=MAX_ITEMS)
    rules: list[RuleRequest] | None = Field(default=None, max_length=MAX_ITEMS)
    objections: list[ObjectionRequest] | None = Field(default=None, max_length=MAX_ITEMS)
    examples: list[ExampleRequest] | None = Field(default=None, max_length=MAX_ITEMS)


class CreatePlaybookRequest(PlaybookContentRequest):
    """HTTP Request schema for creating a Playbook."""

    workspace_id: str = Field(..., description="Owning Workspace ID")
    name: str = Field(..., max_length=255, description="Playbook title")
    description: str = Field(default="", description="Playbook description")
    persona_name: str = Field(default="", description="Persona display name")
    persona_role: str = Field(default="", description="Persona functional role")
    persona_description: str = Field(default="", description="Persona description")
    persona_industry: str = Field(default="", description="Persona target industry")
    tone: str = Field(default="PROFESSIONAL", description=TONES)
    formality: str = Field(default="SEMI_FORMAL", description=FORMALITIES)
    pacing: str = Field(default="MODERATE", description=PACINGS)
    primary_metric: str = Field(default="", description="Primary success metric")
    target_value: float = Field(
        default=0.0, ge=0, allow_inf_nan=False, description="Target value for metric"
    )


class UpdatePlaybookRequest(PlaybookContentRequest):
    """HTTP Request schema for updating a Playbook."""

    name: str = Field(..., max_length=255, description="Playbook title")
    description: str = Field(default="", description="Playbook description")
    persona_name: str = Field(default="", description="Persona display name")
    persona_role: str = Field(default="", description="Persona functional role")
    persona_description: str = Field(default="", description="Persona description")
    persona_industry: str = Field(default="", description="Persona target industry")
    tone: str | None = Field(default=None, description=TONES)
    formality: str | None = Field(default=None, description=FORMALITIES)
    pacing: str | None = Field(default=None, description=PACINGS)
    primary_metric: str | None = Field(default=None, description="Primary success metric")
    target_value: float | None = Field(
        default=None, ge=0, allow_inf_nan=False, description="Target value for metric"
    )


class PublishPlaybookRequest(BaseModel):
    """HTTP Request schema for publishing a Playbook."""

    label: str = Field(
        default="", max_length=255, description="Human-readable version label (e.g., 'v1.0')"
    )
    changelog: str = Field(default="", description="Release changelog summary")


class ArchivePlaybookRequest(BaseModel):
    """HTTP Request schema for archiving a Playbook."""

    reason: str = Field(default="", description="Reason for archiving")


class CreatePlaybookVersionRequest(BaseModel):
    """HTTP Request schema for creating an explicit Playbook version snapshot."""

    label: str = Field(default="", max_length=255, description="Version label")
    changelog: str = Field(default="", description="Changelog notes")
