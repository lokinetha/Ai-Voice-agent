"""
AgentRuntimeService Application Orchestrator for Agent Runtime.

Orchestrates Agent + Published Prompt + Conversation + Knowledge + Gemini LLM Runtime
to generate conversational AI Agent responses cleanly through application ports.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

from shared.kernel.result import Error, Result
from voice.domain.ports.llm_runtime_port import LLMRuntimePort
from voice.infrastructure.adapters.gemini_llm_adapter import LLMProviderError

from agent_runtime.application.dto.agent_runtime_dto import AgentResponse
from agent_runtime.application.ports.agent_config_reader_port import (
    AgentConfigReaderPort,
)
from agent_runtime.application.ports.conversation_context_port import (
    ConversationContextError,
    ConversationContextPort,
)
from agent_runtime.application.ports.knowledge_retrieval_port import (
    KnowledgeRetrievalPort,
)
from agent_runtime.application.ports.published_prompt_reader_port import (
    PublishedPromptReaderPort,
)

logger = logging.getLogger(__name__)

_CUSTOMER_ROLES = ("CUSTOMER", "USER")
_AGENT_ROLES = ("AGENT", "ASSISTANT", "MODEL")


class AgentTurnError(Exception):
    """A streamed agent turn that could not start or was cut short by a failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class AgentRuntimeService:
    """Application-level Orchestrator coordinating cross-context Agent execution."""

    def __init__(
        self,
        agent_config_port: AgentConfigReaderPort,
        published_prompt_port: PublishedPromptReaderPort,
        conversation_context_port: ConversationContextPort,
        knowledge_retrieval_port: KnowledgeRetrievalPort,
        llm_runtime_port: LLMRuntimePort,
    ) -> None:
        """Initialize AgentRuntimeService with required application ports."""
        self._agent_config_port = agent_config_port
        self._published_prompt_port = published_prompt_port
        self._conv_context_port = conversation_context_port
        self._knowledge_port = knowledge_retrieval_port
        self._llm_runtime_port = llm_runtime_port

    async def execute_turn(
        self,
        workspace_id: str,
        agent_id: str,
        conversation_id: str,
        message_text: str,
        correlation_id: str | None = None,
        language: str | None = None,
    ) -> Result[AgentResponse]:
        """Generate the agent's reply and record it in the conversation."""
        prepared = await self._prepare_llm_request(
            workspace_id=workspace_id,
            agent_id=agent_id,
            conversation_id=conversation_id,
            message_text=message_text,
            language=language,
        )
        if prepared.is_failure:
            return Result.fail(prepared.error)
        request = prepared.value

        try:
            llm_result = await self._llm_runtime_port.generate_response(**request)
        except Exception as err:
            return Result.fail(self._to_llm_error(err))

        content_text = getattr(llm_result, "content", str(llm_result))
        if not content_text.strip():
            return Result.fail(self._empty_response_error())

        try:
            await self._conv_context_port.append_message(
                conversation_id=conversation_id,
                role="AGENT",
                content=content_text,
            )
        except ConversationContextError as err:
            return Result.fail(Error(err.code, err.message))

        prompt_tokens = int(getattr(llm_result, "prompt_tokens", 0))
        candidate_tokens = int(getattr(llm_result, "candidate_tokens", 0))
        return Result.ok(
            AgentResponse(
                content=content_text,
                agent_id=agent_id,
                conversation_id=conversation_id,
                workspace_id=workspace_id,
                correlation_id=correlation_id or f"{workspace_id}:{conversation_id}",
                model_name=str(
                    getattr(llm_result, "model", request["runtime_config"]["model_name"])
                ),
                finish_reason=str(getattr(llm_result, "finish_reason", "STOP")),
                prompt_tokens=prompt_tokens,
                candidate_tokens=candidate_tokens,
                total_tokens=int(
                    getattr(llm_result, "total_tokens", prompt_tokens + candidate_tokens)
                ),
                latency_ms=float(getattr(llm_result, "latency_ms", 0.0)),
            )
        )

    async def execute_turn_stream(
        self,
        workspace_id: str,
        agent_id: str,
        conversation_id: str,
        message_text: str,
        language: str | None = None,
    ) -> AsyncGenerator[str]:
        """Yield the agent's reply as text deltas.

        The reply is NOT recorded: a live caller may be interrupted, so it stores what was
        actually spoken. Every failure, including one before the first delta, is raised as
        ``AgentTurnError``. Closing the generator cancels the underlying LLM stream.
        """
        prepared = await self._prepare_llm_request(
            workspace_id=workspace_id,
            agent_id=agent_id,
            conversation_id=conversation_id,
            message_text=message_text,
            language=language,
        )
        if prepared.is_failure:
            raise AgentTurnError(prepared.error.code, prepared.error.message)

        has_text = False
        try:
            async with aclosing(
                self._llm_runtime_port.generate_response_stream(**prepared.value)
            ) as deltas:
                async for delta in deltas:
                    if delta:
                        has_text = has_text or not delta.isspace()
                        yield delta
        except Exception as err:
            error = self._to_llm_error(err)
            raise AgentTurnError(error.code, error.message) from err

        if not has_text:
            error = self._empty_response_error()
            raise AgentTurnError(error.code, error.message)

    async def _prepare_llm_request(
        self,
        workspace_id: str,
        agent_id: str,
        conversation_id: str,
        message_text: str,
        language: str | None,
    ) -> Result[dict[str, Any]]:
        """Collect agent, prompt, history and knowledge into ``LLMRuntimePort`` arguments."""
        if not workspace_id or not agent_id or not conversation_id:
            return Result.fail(
                Error("VALIDATION_ERROR", "workspace_id, agent_id, and conversation_id required")
            )
        if not message_text or not message_text.strip():
            return Result.fail(Error("VALIDATION_ERROR", "message_text cannot be empty"))

        agent_config = await self._agent_config_port.get_agent_config(
            workspace_id=workspace_id, agent_id=agent_id
        )
        if agent_config is None or not agent_config.is_active:
            return Result.fail(
                Error("AGENT_NOT_FOUND", f"Agent '{agent_id}' not found or inactive")
            )

        published_prompt = await self._published_prompt_port.get_published_prompt(
            workspace_id=workspace_id, agent_id=agent_id
        )
        if published_prompt is None or not published_prompt.is_published:
            return Result.fail(
                Error("PROMPT_NOT_PUBLISHED", f"Published prompt for agent '{agent_id}' not found")
            )

        runtime_config: dict[str, Any] = {
            "temperature": agent_config.temperature,
            "max_output_tokens": agent_config.max_output_tokens,
            "model_name": agent_config.model_name,
        }
        if language:
            runtime_config["language"] = language

        return Result.ok(
            {
                "workspace_id": workspace_id,
                "agent_id": agent_id,
                "conversation_id": conversation_id,
                "prompt_text": message_text,
                "compiled_prompt": published_prompt.compiled_template
                + self._language_instruction(language),
                "conversation_context": await self._load_history(
                    conversation_id, message_text, agent_config.history_window
                ),
                "runtime_config": runtime_config,
                "knowledge_context": await self._retrieve_knowledge(workspace_id, message_text),
            }
        )

    async def _load_history(
        self, conversation_id: str, message_text: str, window: int
    ) -> list[dict[str, str]]:
        """Return the latest turns before the current message, oldest first."""
        # One extra turn: callers usually record the current message before asking for a reply,
        # and it must not be sent to the model twice.
        turns = await self._conv_context_port.get_conversation_history(
            conversation_id, limit=window + 1
        )
        if (
            turns
            and turns[-1].role.upper() in _CUSTOMER_ROLES
            and turns[-1].content.strip() == message_text.strip()
        ):
            turns = turns[:-1]
        return [
            {
                "role": "assistant" if turn.role.upper() in _AGENT_ROLES else "user",
                "content": turn.content,
            }
            for turn in turns[-window:]
        ]

    async def _retrieve_knowledge(self, workspace_id: str, query: str) -> list[str]:
        """Return knowledge snippets; the agent still answers when retrieval is unavailable."""
        try:
            return await self._knowledge_port.retrieve_knowledge(
                workspace_id=workspace_id, query=query
            )
        except Exception:
            logger.warning("Knowledge retrieval failed; answering without it", exc_info=True)
            return []

    @staticmethod
    def _language_instruction(language: str | None) -> str:
        code = (language or "").strip().lower()
        if code in ("", "auto"):
            return ""
        if code.startswith("te"):
            text = "Respond ONLY in Telugu (తెలుగు). Use Telugu script. Do not respond in English."
        elif code.startswith("en"):
            text = "Respond in English."
        else:
            text = f"Respond ONLY in {language}. Use native script. Do not respond in English."
        return f"\n\n[System Instruction: {text}]"

    @staticmethod
    def _to_llm_error(err: Exception) -> Error:
        """Map an LLM failure; provider errors carry sanitized messages, others may not."""
        if isinstance(err, LLMProviderError):
            return Error(err.code, err.message)
        logger.error("LLM execution failed", exc_info=err)
        return Error("LLM_PROVIDER_ERROR", "LLM execution failed")

    @staticmethod
    def _empty_response_error() -> Error:
        return Error("LLM_PROVIDER_ERROR", "The language model returned an empty response")
