"""
AgentAssemblyService: turns an AgentBlueprint into a published, ready-to-talk agent.

Runs the regular playbook, prompt and agent handlers inside one transaction, so either
everything exists and is published or nothing does.
"""

from __future__ import annotations

from collections.abc import Iterable

from agent.application.commands.create_agent import CreateAgentCommand
from agent.application.commands.publish_agent import PublishAgentCommand
from agent.application.commands.update_agent import UpdateAgentCommand
from agent.application.dto.agent_dto import AgentDTO
from agent.bootstrap.dependency_injection import AgentContainer
from identity.bootstrap.dependency_injection import SqlAlchemyUnitOfWork
from playbook.application.commands.create_playbook import CreatePlaybookCommand
from playbook.application.commands.playbook_content import (
    ExampleInput,
    GoalInput,
    ObjectionInput,
    PlaybookContent,
    RuleInput,
    StageInput,
)
from playbook.application.commands.publish_playbook import PublishPlaybookCommand
from playbook.bootstrap.dependency_injection import PlaybookContainer
from prompt.application.commands.compile_prompt import CompilePromptCommand
from prompt.application.commands.create_prompt import CreatePromptCommand
from prompt.application.commands.publish_prompt import PublishPromptCommand
from prompt.bootstrap.dependency_injection import PromptContainer
from shared.kernel.result import Error, Result
from sqlalchemy.ext.asyncio import AsyncSession

from app.runtime import Runtime
from app.services.agent_blueprint import AgentBlueprint

MAX_NAME = 255  # names of agents, playbooks, prompts, goals, stages and rules
MAX_CATEGORY = 100
MAX_ITEMS = 100  # same limit per list as the playbook API

DEFAULT_GOAL = GoalInput(
    name="Help the customer",
    description="Understand what the customer needs and resolve it in this conversation.",
)


class AgentAssemblyService:
    """Builds playbook, prompt and agent from a blueprint.

    ``assemble`` commits the session on success. On failure it undoes only its own work and
    leaves the caller's transaction open.
    """

    def __init__(self, session: AsyncSession, runtime: Runtime) -> None:
        self._session = session
        uow = _FlushOnlyUnitOfWork(session)
        self._agents = AgentContainer(session, uow, runtime.settings)
        self._playbooks = PlaybookContainer(session, uow)
        self._prompts = PromptContainer(session, uow)

    async def assemble(
        self,
        workspace_id: str,
        name: str,
        blueprint: AgentBlueprint,
        language: str = "en-IN",
        agent_type: str = "SUPPORT",
    ) -> Result[AgentDTO]:
        """Create and publish an agent that can be talked to immediately.

        The blueprint may be LLM output: blank, duplicate and overlong parts are tolerated.
        """
        try:
            async with self._session.begin_nested():
                agent = await self._build(workspace_id, name, blueprint, language, agent_type)
        except _StepFailed as failure:
            return Result.fail(failure.error)
        await self._session.commit()
        return Result.ok(agent)

    async def _build(
        self,
        workspace_id: str,
        name: str,
        blueprint: AgentBlueprint,
        language: str,
        agent_type: str,
    ) -> AgentDTO:
        # The agent comes first because its checks (plan limit, name, language) fail most often.
        agent = _require(
            await self._agents.get_create_agent_handler().handle(
                CreateAgentCommand(
                    workspace_id=workspace_id,
                    name=_clip(name, MAX_NAME),
                    agent_type=agent_type,
                    language=language,
                )
            )
        )

        playbook = _require(
            await self._playbooks.get_create_playbook_handler().handle(
                _playbook_command(workspace_id, agent.name, blueprint)
            )
        )
        _require(
            await self._playbooks.get_publish_playbook_handler().handle(
                PublishPlaybookCommand(playbook_id=playbook.id)
            )
        )

        prompt = _require(
            await self._prompts.get_create_prompt_handler().handle(
                CreatePromptCommand(
                    workspace_id=workspace_id, name=_clip(f"{agent.name} prompt", MAX_NAME)
                )
            )
        )
        _require(
            await self._prompts.get_compile_prompt_handler().handle(
                CompilePromptCommand(prompt_id=prompt.id, playbook_id=playbook.id)
            )
        )
        _require(
            await self._prompts.get_publish_prompt_handler().handle(
                PublishPromptCommand(prompt_id=prompt.id)
            )
        )

        _require(
            await self._agents.get_update_agent_handler().handle(
                UpdateAgentCommand(
                    agent_id=agent.id, playbook_id=playbook.id, prompt_id=prompt.id
                )
            )
        )
        return _require(
            await self._agents.get_publish_agent_handler().handle(
                PublishAgentCommand(agent_id=agent.id)
            )
        )


class _FlushOnlyUnitOfWork(SqlAlchemyUnitOfWork):
    """Lets every handler take part in the savepoint that ``assemble`` controls."""

    async def commit(self) -> None:
        await self._session.flush()

    async def rollback(self) -> None:
        """Leave it to the savepoint, which sees the same exception."""


class _StepFailed(Exception):
    """Carries a handler's error out of the savepoint, which rolls it back."""

    def __init__(self, error: Error) -> None:
        super().__init__(error.message)
        self.error = error


def _require[T](result: Result[T]) -> T:
    if result.is_failure:
        raise _StepFailed(result.error)
    return result.value


# ── Blueprint clean-up ────────────────────────────────────────────────────────


def _playbook_command(
    workspace_id: str, agent_name: str, blueprint: AgentBlueprint
) -> CreatePlaybookCommand:
    defaults = AgentBlueprint()
    return CreatePlaybookCommand(
        workspace_id=workspace_id,
        name=_clip(f"{agent_name} playbook", MAX_NAME),
        description=_clean(blueprint.description),
        persona_name=_clean(blueprint.persona_name) or defaults.persona_name,
        persona_role=_clean(blueprint.persona_role) or defaults.persona_role,
        persona_description=_clean(blueprint.persona_description),
        persona_industry=_clean(blueprint.industry),
        tone=blueprint.tone,
        formality=blueprint.formality,
        pacing=blueprint.pacing,
        content=_content(blueprint),
    )


def _content(blueprint: AgentBlueprint) -> PlaybookContent:
    """Keep every usable item: a missing title is derived, an item without substance dropped."""
    goals = _distinct(
        GoalInput(
            name=_title(g.name, g.description),
            description=_clean(g.description),
            priority=g.priority,
            is_mandatory=g.is_mandatory,
        )
        for g in blueprint.goals
        if _clean(g.name) or _clean(g.description)
    )
    stages = _distinct(
        StageInput(name=_title(s.name, s.description), description=_clean(s.description))
        for s in blueprint.stages
        if _clean(s.name) or _clean(s.description)
    )
    rules = _distinct(
        RuleInput(
            name=_title(r.name, r.action),
            condition=_clean(r.condition),
            action=_clean(r.action) or _clean(r.name),
            is_strict=r.is_strict,
        )
        for r in blueprint.rules
        if _clean(r.action) or _clean(r.name)
    )
    objections = _distinct(
        ObjectionInput(
            trigger_phrase=_clean(o.trigger_phrase),
            objection_category=_clip(o.category, MAX_CATEGORY) or "GENERAL",
            response_strategy=_clean(o.response_strategy) or _clean(o.recommended_response),
            recommended_response=_clean(o.recommended_response),
        )
        for o in blueprint.objections
        if _clean(o.trigger_phrase)
        and (_clean(o.response_strategy) or _clean(o.recommended_response))
    )
    examples = _distinct(
        ExampleInput(
            scenario=_clean(e.scenario) or "Typical conversation",
            user_input=_clean(e.user_input),
            ideal_response=_clean(e.ideal_response),
        )
        for e in blueprint.examples
        if _clean(e.user_input) and _clean(e.ideal_response)
    )
    return PlaybookContent(
        goals=goals or (DEFAULT_GOAL,),
        stages=tuple(
            StageInput(name=s.name, order=order, description=s.description)
            for order, s in enumerate(stages, start=1)
        ),
        rules=rules,
        objections=objections,
        examples=examples,
    )


def _distinct[T](items: Iterable[T]) -> tuple[T, ...]:
    """Drop exact repetitions, keeping the first occurrence and the order."""
    return tuple(dict.fromkeys(items))[:MAX_ITEMS]


def _title(name: str, text: str) -> str:
    """The item's name, or the beginning of its text when the name is blank."""
    return _clip(name, MAX_NAME) or _clip(text, 60)


def _clip(text: str, length: int) -> str:
    return _clean(text)[:length].rstrip()


def _clean(text: str) -> str:
    """Strip whitespace and characters PostgreSQL text cannot hold (NUL, lone surrogates)."""
    return text.encode("utf-8", "ignore").decode("utf-8").replace("\x00", "").strip()
