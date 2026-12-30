"""
AgentBlueprint: everything needed to assemble a ready-to-talk agent in one step.

Also used as the LLM output schema when cloning an agent from recordings, so keep the
fields simple (no unions, no free-form dicts) and the descriptions meaningful.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class BlueprintGoal(BaseModel):
    name: str = Field(description="Short goal name")
    description: str = ""
    priority: int = Field(default=1, ge=1, le=10, description="1 is most important")
    is_mandatory: bool = True


class BlueprintStage(BaseModel):
    name: str = Field(description="Conversation stage, e.g. Greeting, Discovery, Closing")
    description: str = Field(default="", description="What the agent does in this stage")


class BlueprintRule(BaseModel):
    name: str
    condition: str = Field(default="", description="When the rule applies")
    action: str = Field(description="What the agent must do")
    is_strict: bool = True


class BlueprintObjection(BaseModel):
    trigger_phrase: str = Field(description="What the customer says")
    category: str = Field(default="GENERAL", description="PRICE, TRUST, TIMING, NEED, GENERAL")
    response_strategy: str
    recommended_response: str = ""


class BlueprintExample(BaseModel):
    scenario: str
    user_input: str
    ideal_response: str


class AgentBlueprint(BaseModel):
    """Behavioral description of an agent."""

    persona_name: str = Field(default="Asha", description="First name the agent uses for itself")
    persona_role: str = Field(default="Customer support representative")
    persona_description: str = ""
    industry: str = ""
    description: str = Field(default="", description="One-paragraph summary of what the agent does")
    tone: Literal["PROFESSIONAL", "FRIENDLY", "EMPATHETIC", "ASSERTIVE", "CASUAL"] = "FRIENDLY"
    formality: Literal["FORMAL", "SEMI_FORMAL", "INFORMAL"] = "SEMI_FORMAL"
    pacing: Literal["SLOW", "MODERATE", "FAST"] = "MODERATE"
    goals: list[BlueprintGoal] = Field(default_factory=list)
    stages: list[BlueprintStage] = Field(default_factory=list)
    rules: list[BlueprintRule] = Field(default_factory=list)
    objections: list[BlueprintObjection] = Field(default_factory=list)
    examples: list[BlueprintExample] = Field(default_factory=list)
