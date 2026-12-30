"""
Playbook content carried by the create and update commands.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.result import Error, Result
from shared.kernel.value_objects import EntityId

from playbook.domain.entities.playbook import Playbook
from playbook.domain.entities.playbook_example import PlaybookExample
from playbook.domain.entities.playbook_goal import PlaybookGoal
from playbook.domain.entities.playbook_objection import PlaybookObjection
from playbook.domain.entities.playbook_rule import PlaybookRule
from playbook.domain.entities.playbook_stage import PlaybookStage
from playbook.domain.entities.playbook_transition import PlaybookTransition
from playbook.domain.value_objects.persona import Persona


@dataclass(frozen=True)
class GoalInput:
    name: str
    description: str = ""
    priority: int = 1
    is_mandatory: bool = True


@dataclass(frozen=True)
class StageInput:
    name: str
    order: int = 1
    description: str = ""
    goals: tuple[GoalInput, ...] = ()


@dataclass(frozen=True)
class TransitionInput:
    """Connects two stages of the same playbook by their names."""

    from_stage: str
    to_stage: str
    condition: str = ""


@dataclass(frozen=True)
class RuleInput:
    name: str
    action: str
    condition: str = ""
    is_strict: bool = True


@dataclass(frozen=True)
class ObjectionInput:
    trigger_phrase: str
    response_strategy: str
    objection_category: str = "GENERAL"
    recommended_response: str = ""


@dataclass(frozen=True)
class ExampleInput:
    scenario: str
    user_input: str
    ideal_response: str
    explanation: str = ""


@dataclass(frozen=True)
class PlaybookContent:
    """Parts of a playbook to write; ``None`` leaves a part unchanged."""

    goals: tuple[GoalInput, ...] | None = None
    stages: tuple[StageInput, ...] | None = None
    transitions: tuple[TransitionInput, ...] | None = None
    rules: tuple[RuleInput, ...] | None = None
    objections: tuple[ObjectionInput, ...] | None = None
    examples: tuple[ExampleInput, ...] | None = None

    def apply_to(self, playbook: Playbook) -> Result[None]:
        """Build the entities and replace the given parts of ``playbook``."""
        if self == PlaybookContent():
            return Result.ok(None)
        try:
            stages = None if self.stages is None else [_stage(s) for s in self.stages]
            stage_ids = {s.name: s.id for s in (playbook.stages if stages is None else stages)}
            return playbook.replace_content(
                goals=None if self.goals is None else [_goal(g) for g in self.goals],
                stages=stages,
                transitions=None
                if self.transitions is None
                else [_transition(t, stage_ids) for t in self.transitions],
                rules=None if self.rules is None else [_rule(r) for r in self.rules],
                objections=None
                if self.objections is None
                else [_objection(o) for o in self.objections],
                examples=None if self.examples is None else [_example(e) for e in self.examples],
            )
        except ValueError as err:
            return Result.fail(Error("VALIDATION_ERROR", str(err)))


def build_persona(name: str, role: str, description: str, industry: str) -> Result[Persona | None]:
    """Build the persona, or ``None`` when no persona field was given at all."""
    if not (name or role or description or industry):
        return Result.ok(None)
    try:
        return Result.ok(
            Persona(name=name, role=role, description=description, industry=industry)
        )
    except ValueError as err:
        return Result.fail(Error("VALIDATION_ERROR", str(err)))


def _goal(data: GoalInput) -> PlaybookGoal:
    return PlaybookGoal(
        id=EntityId(),
        name=data.name,
        description=data.description,
        priority=data.priority,
        is_mandatory=data.is_mandatory,
    )


def _stage(data: StageInput) -> PlaybookStage:
    return PlaybookStage(
        id=EntityId(),
        name=data.name,
        order=data.order,
        description=data.description,
        goals=[_goal(g) for g in data.goals],
    )


def _transition(data: TransitionInput, stage_ids: dict[str, EntityId]) -> PlaybookTransition:
    for name in (data.from_stage, data.to_stage):
        if name.strip() not in stage_ids:
            raise ValueError(f"Transition refers to unknown stage '{name}'")
    return PlaybookTransition(
        id=EntityId(),
        from_stage_id=stage_ids[data.from_stage.strip()],
        to_stage_id=stage_ids[data.to_stage.strip()],
        condition=data.condition,
    )


def _rule(data: RuleInput) -> PlaybookRule:
    return PlaybookRule(
        id=EntityId(),
        name=data.name,
        condition=data.condition,
        action=data.action,
        is_strict=data.is_strict,
    )


def _objection(data: ObjectionInput) -> PlaybookObjection:
    return PlaybookObjection(
        id=EntityId(),
        trigger_phrase=data.trigger_phrase,
        objection_category=data.objection_category,
        response_strategy=data.response_strategy,
        recommended_response=data.recommended_response,
    )


def _example(data: ExampleInput) -> PlaybookExample:
    return PlaybookExample(
        id=EntityId(),
        scenario=data.scenario,
        user_input=data.user_input,
        ideal_response=data.ideal_response,
        explanation=data.explanation,
    )
