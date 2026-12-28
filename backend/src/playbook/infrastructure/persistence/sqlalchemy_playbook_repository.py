"""
SQLAlchemy 2.x Repository Implementation for Playbook Aggregate Root.
"""

from __future__ import annotations

from shared.kernel.specification import Specification
from shared.kernel.value_objects import EntityId, PlaybookId, Timestamp, WorkspaceId
from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from playbook.domain.entities.playbook import Playbook
from playbook.domain.entities.playbook_example import PlaybookExample
from playbook.domain.entities.playbook_goal import PlaybookGoal
from playbook.domain.entities.playbook_objection import PlaybookObjection
from playbook.domain.entities.playbook_rule import PlaybookRule
from playbook.domain.entities.playbook_stage import PlaybookStage
from playbook.domain.entities.playbook_transition import PlaybookTransition
from playbook.domain.repositories.playbook_repository import PlaybookRepository
from playbook.domain.value_objects.communication_style import (
    CommunicationStyle,
    FormalityLevel,
    PacingType,
    ToneType,
)
from playbook.domain.value_objects.persona import Persona
from playbook.domain.value_objects.playbook_status import (
    PlaybookStatus,
    PlaybookStatusType,
)
from playbook.domain.value_objects.playbook_version_info import PlaybookVersionInfo
from playbook.domain.value_objects.success_criteria import SuccessCriteria
from playbook.infrastructure.persistence.models import (
    PlaybookExampleModel,
    PlaybookGoalModel,
    PlaybookModel,
    PlaybookObjectionModel,
    PlaybookRuleModel,
    PlaybookStageGoalModel,
    PlaybookStageModel,
    PlaybookTransitionModel,
    PlaybookVersionModel,
)
from playbook.infrastructure.persistence.snapshots import from_snapshot, to_snapshot


class SqlAlchemyPlaybookRepository(PlaybookRepository):
    """SQLAlchemy implementation of PlaybookRepository."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        # Holding on to loaded rows keeps their version for the optimistic check in save().
        self._loaded: dict[str, PlaybookModel] = {}

    async def get_by_id(self, id: PlaybookId) -> Playbook | None:
        """Retrieve Playbook aggregate by ID."""
        model = await self._session.get(PlaybookModel, str(id.value))
        if model is None:
            return None
        self._loaded[model.id] = model
        return self._to_aggregate(model)

    async def find_by_workspace(self, workspace_id: WorkspaceId) -> list[Playbook]:
        """Find all Playbooks in target Workspace, oldest first."""
        stmt = (
            select(PlaybookModel)
            .where(PlaybookModel.workspace_id == str(workspace_id.value))
            .order_by(PlaybookModel.created_at, PlaybookModel.id)
        )
        models = (await self._session.scalars(stmt)).all()
        return [self._to_aggregate(m) for m in models]

    async def find_published_version(
        self, playbook_id: PlaybookId, version_number: int
    ) -> Playbook | None:
        """Find a specific published version snapshot of a Playbook."""
        version = await self._session.get(
            PlaybookVersionModel, (str(playbook_id.value), version_number)
        )
        return self._from_version(version)

    async def find_latest_published(self, playbook_id: PlaybookId) -> Playbook | None:
        """Find the published version currently in use."""
        stmt = (
            select(PlaybookVersionModel)
            .join(PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id)
            .where(
                PlaybookModel.id == str(playbook_id.value),
                PlaybookModel.status != PlaybookStatusType.ARCHIVED.value,
            )
            .order_by(PlaybookVersionModel.version_number.desc())
            .limit(1)
        )
        return self._from_version(await self._session.scalar(stmt))

    async def save(self, aggregate: Playbook) -> None:
        """Persist or update Playbook aggregate root; a published one is also snapshotted."""
        model = self._to_model(aggregate)
        snapshot = to_snapshot(model) if aggregate.status.is_published else None

        existing = await self._session.get(PlaybookModel, model.id)
        if existing is None:
            self._session.add(model)
        else:
            # merge() accepts only the loaded version; the UPDATE verifies it and stores the new one.
            model.version = existing.version
            merged = await self._session.merge(model)
            merged.version = aggregate.version
        await self._session.flush()

        if snapshot is not None:
            # A version that was already published is never rewritten.
            await self._session.execute(
                insert(PlaybookVersionModel)
                .values(
                    playbook_id=str(aggregate.id.value),
                    version_number=aggregate.version_info.version_number,
                    snapshot=snapshot,
                )
                .on_conflict_do_nothing()
            )

    async def delete(self, aggregate: Playbook) -> None:
        """Delete Playbook aggregate from persistence."""
        stmt = sql_delete(PlaybookModel).where(PlaybookModel.id == str(aggregate.id.value))
        await self._session.execute(stmt)

    async def find(self, spec: Specification[Playbook]) -> list[Playbook]:
        """Find Playbook aggregates satisfying specification filter."""
        stmt = select(PlaybookModel)
        result = await self._session.execute(stmt)
        aggregates = [self._to_aggregate(m) for m in result.scalars().all()]
        return [a for a in aggregates if spec.is_satisfied_by(a)]

    async def count(self, spec: Specification[Playbook]) -> int:
        """Count Playbook aggregates satisfying specification filter."""
        return len(await self.find(spec))

    def _from_version(self, version: PlaybookVersionModel | None) -> Playbook | None:
        """Rebuild the Playbook as it was when ``version`` was published."""
        if version is None:
            return None
        return self._to_aggregate(from_snapshot(PlaybookModel, version.snapshot))

    def _to_model(self, aggregate: Playbook) -> PlaybookModel:
        """Map domain Playbook to ORM PlaybookModel."""
        persona_json = None
        if aggregate.persona is not None:
            persona_json = {
                "name": aggregate.persona.name,
                "role": aggregate.persona.role,
                "description": aggregate.persona.description,
                "industry": aggregate.persona.industry,
            }

        style_json = {
            "tone": aggregate.communication_style.tone.value,
            "formality": aggregate.communication_style.formality.value,
            "pacing": aggregate.communication_style.pacing.value,
            "vocabulary_level": aggregate.communication_style.vocabulary_level,
            "use_filler_words": aggregate.communication_style.use_filler_words,
        }

        criteria_json = None
        if aggregate.success_criteria is not None:
            criteria_json = {
                "primary_metric": aggregate.success_criteria.primary_metric,
                "target_value": aggregate.success_criteria.target_value,
                "secondary_metrics": list(aggregate.success_criteria.secondary_metrics),
                "description": aggregate.success_criteria.description,
            }

        return PlaybookModel(
            id=str(aggregate.id.value),
            workspace_id=str(aggregate.workspace_id.value),
            name=aggregate.name,
            description=aggregate.description,
            status=aggregate.status.value.value,
            version_number=aggregate.version_info.version_number,
            version_label=aggregate.version_info.label,
            version_changelog=aggregate.version_info.changelog,
            persona_json=persona_json,
            communication_style_json=style_json,
            success_criteria_json=criteria_json,
            version=aggregate.version,
            created_at=aggregate.created_at.value,
            goals=[
                PlaybookGoalModel(
                    id=str(g.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    name=g.name,
                    description=g.description,
                    priority=g.priority,
                    is_mandatory=g.is_mandatory,
                    created_at=g.created_at.value,
                )
                for position, g in enumerate(aggregate.goals)
            ],
            stages=[
                PlaybookStageModel(
                    id=str(s.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    name=s.name,
                    order=s.order,
                    description=s.description,
                    created_at=s.created_at.value,
                    goals=[
                        PlaybookStageGoalModel(
                            id=str(g.id.value),
                            stage_id=str(s.id.value),
                            position=goal_position,
                            name=g.name,
                            description=g.description,
                            priority=g.priority,
                            is_mandatory=g.is_mandatory,
                            created_at=g.created_at.value,
                        )
                        for goal_position, g in enumerate(s.goals)
                    ],
                )
                for position, s in enumerate(aggregate.stages)
            ],
            rules=[
                PlaybookRuleModel(
                    id=str(r.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    name=r.name,
                    condition=r.condition,
                    action=r.action,
                    is_strict=r.is_strict,
                    created_at=r.created_at.value,
                )
                for position, r in enumerate(aggregate.rules)
            ],
            objections=[
                PlaybookObjectionModel(
                    id=str(o.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    trigger_phrase=o.trigger_phrase,
                    objection_category=o.objection_category,
                    response_strategy=o.response_strategy,
                    recommended_response=o.recommended_response,
                    created_at=o.created_at.value,
                )
                for position, o in enumerate(aggregate.objections)
            ],
            examples=[
                PlaybookExampleModel(
                    id=str(e.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    scenario=e.scenario,
                    user_input=e.user_input,
                    ideal_response=e.ideal_response,
                    explanation=e.explanation,
                    created_at=e.created_at.value,
                )
                for position, e in enumerate(aggregate.examples)
            ],
            transitions=[
                PlaybookTransitionModel(
                    id=str(t.id.value),
                    playbook_id=str(aggregate.id.value),
                    position=position,
                    from_stage_id=str(t.from_stage_id.value),
                    to_stage_id=str(t.to_stage_id.value),
                    condition=t.condition,
                    created_at=t.created_at.value,
                )
                for position, t in enumerate(aggregate.transitions)
            ],
        )

    @staticmethod
    def _to_goal(model: PlaybookGoalModel | PlaybookStageGoalModel) -> PlaybookGoal:
        """Map a goal row of a playbook or stage to its domain entity."""
        return PlaybookGoal(
            id=EntityId(model.id),
            name=model.name,
            description=model.description,
            priority=model.priority,
            is_mandatory=model.is_mandatory,
            created_at=Timestamp(model.created_at),
        )

    def _to_aggregate(self, model: PlaybookModel) -> Playbook:
        """Map ORM PlaybookModel to domain Playbook aggregate root."""
        persona = None
        if model.persona_json:
            persona = Persona(
                name=model.persona_json.get("name", ""),
                role=model.persona_json.get("role", ""),
                description=model.persona_json.get("description", ""),
                industry=model.persona_json.get("industry", ""),
            )

        comm_style = CommunicationStyle.default()
        if model.communication_style_json:
            comm_style = CommunicationStyle(
                tone=ToneType(model.communication_style_json["tone"]),
                formality=FormalityLevel(model.communication_style_json["formality"]),
                pacing=PacingType(model.communication_style_json["pacing"]),
                vocabulary_level=model.communication_style_json["vocabulary_level"],
                use_filler_words=model.communication_style_json["use_filler_words"],
            )

        criteria = None
        if model.success_criteria_json:
            criteria = SuccessCriteria(
                primary_metric=model.success_criteria_json.get("primary_metric", ""),
                target_value=model.success_criteria_json.get("target_value", 0.0),
                secondary_metrics=tuple(
                    model.success_criteria_json.get("secondary_metrics", [])
                ),
                description=model.success_criteria_json.get("description", ""),
            )

        version_info = PlaybookVersionInfo(
            version_number=model.version_number,
            label=model.version_label,
            changelog=model.version_changelog,
        )

        goals = [self._to_goal(g) for g in model.goals]

        stages = [
            PlaybookStage(
                id=EntityId(s.id),
                name=s.name,
                order=s.order,
                description=s.description,
                goals=[self._to_goal(g) for g in s.goals],
                created_at=Timestamp(s.created_at),
            )
            for s in model.stages
        ]

        rules = [
            PlaybookRule(
                id=EntityId(r.id),
                name=r.name,
                condition=r.condition,
                action=r.action,
                is_strict=r.is_strict,
                created_at=Timestamp(r.created_at),
            )
            for r in model.rules
        ]

        objections = [
            PlaybookObjection(
                id=EntityId(o.id),
                trigger_phrase=o.trigger_phrase,
                objection_category=o.objection_category,
                response_strategy=o.response_strategy,
                recommended_response=o.recommended_response,
                created_at=Timestamp(o.created_at),
            )
            for o in model.objections
        ]

        examples = [
            PlaybookExample(
                id=EntityId(e.id),
                scenario=e.scenario,
                user_input=e.user_input,
                ideal_response=e.ideal_response,
                explanation=e.explanation,
                created_at=Timestamp(e.created_at),
            )
            for e in model.examples
        ]

        transitions = [
            PlaybookTransition(
                id=EntityId(t.id),
                from_stage_id=EntityId(t.from_stage_id),
                to_stage_id=EntityId(t.to_stage_id),
                condition=t.condition,
                created_at=Timestamp(t.created_at),
            )
            for t in model.transitions
        ]

        return Playbook(
            id=PlaybookId(model.id),
            workspace_id=WorkspaceId(model.workspace_id),
            name=model.name,
            description=model.description,
            status=PlaybookStatus(PlaybookStatusType(model.status)),
            version_info=version_info,
            persona=persona,
            communication_style=comm_style,
            success_criteria=criteria,
            goals=goals,
            stages=stages,
            rules=rules,
            objections=objections,
            examples=examples,
            transitions=transitions,
            created_at=Timestamp(model.created_at),
            version=model.version,
        )
