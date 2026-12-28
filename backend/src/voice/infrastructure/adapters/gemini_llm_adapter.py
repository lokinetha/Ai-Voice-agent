"""
Production Gemini Adapter implementing LLMRuntimePort for Voice Bounded Context.

Uses Google's official Gemini Python SDK with env configuration, controlled retries,
exponential backoff, error mapping, timeout handling, and secret sanitization.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from typing import Any

from voice.domain.ports.llm_runtime_port import LLMRuntimePort
from voice.infrastructure.adapters.llm_dto import LLMResponseDTO

logger = logging.getLogger(__name__)

_MODEL_ROLES = ("agent", "assistant", "model", "supervisor")
_TRANSIENT_STATUS_CODES = (408, 429, 500, 502, 503, 504)
# Added to the output limit of models that cannot skip thinking: thoughts count towards it.
_THINKING_HEADROOM_TOKENS = 2048


class LLMProviderError(Exception):
    """Controlled exception for LLM provider errors with sanitized error messages."""

    def __init__(self, message: str, code: str = "LLM_PROVIDER_ERROR") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLMTimeoutError(LLMProviderError):
    """Controlled exception for LLM provider timeouts."""

    def __init__(self, message: str = "LLM generation timed out") -> None:
        super().__init__(message=message, code="LLM_TIMEOUT")


class GeminiLLMAdapter(LLMRuntimePort):
    """Production Gemini adapter implementing LLMRuntimePort."""

    def __init__(
        self,
        api_key: str | None = None,
        model_name: str | None = None,
        client: Any | None = None,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        retry_delay_seconds: float = 0.5,
        stream_timeout_seconds: float = 10.0,
    ) -> None:
        """Initialize Gemini adapter.

        Args:
            api_key: Defaults to the environment variable GEMINI_API_KEY.
            model_name: Model for agents that do not choose one.
            client: Ready google-genai client, used instead of creating one.
            timeout_seconds: Limit for a complete response, or for the start of a stream,
                including retries.
            max_retries: Additional attempts after a transient failure.
            retry_delay_seconds: Wait before the first retry; doubles each time.
            stream_timeout_seconds: Longest silence accepted from one stream.
        """
        self._api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        self._model_name = model_name or os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._retry_delay_seconds = retry_delay_seconds
        self._stream_timeout_seconds = stream_timeout_seconds
        self._client = client
        self._client_lock = asyncio.Lock()
        self._always_thinking_models: set[str] = set()
        self._unavailable_models: set[str] = set()

    @property
    def model_name(self) -> str:
        return self._model_name

    async def warm_up(self) -> None:
        """Load the SDK now, so the first answer is not delayed by several seconds."""
        await self._get_client()

    async def close(self) -> None:
        """Release the connections to the Gemini API."""
        if self._client is not None and hasattr(self._client.aio, "aclose"):
            await self._client.aio.aclose()

    async def generate_response(
        self,
        workspace_id: str,
        agent_id: str,
        conversation_id: str,
        prompt_text: str,
        compiled_prompt: str = "",
        conversation_context: list[dict[str, str]] | None = None,
        runtime_config: dict[str, Any] | None = None,
        knowledge_context: list[str] | None = None,
        tool_definitions: list[dict[str, Any]] | None = None,
    ) -> LLMResponseDTO:
        """Generate AI Agent response with retry, backoff, and timeout handling."""
        started = time.perf_counter()
        contents = self._build_contents(prompt_text, conversation_context)
        system_instruction = self._build_system_instruction(compiled_prompt, knowledge_context)
        config = runtime_config or {}

        async def generate(client: Any, model: str) -> LLMResponseDTO:
            response = await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=self._build_config(model, system_instruction, config),
            )
            text = _text_of(response)
            finish_reason = _finish_reason(response)
            if not text.strip():
                raise _no_text_error(finish_reason)
            usage = getattr(response, "usage_metadata", None)
            prompt_tokens = getattr(usage, "prompt_token_count", 0) or 0
            candidate_tokens = getattr(usage, "candidates_token_count", 0) or 0
            return LLMResponseDTO(
                content=text,
                model=model,
                finish_reason=finish_reason or "STOP",
                prompt_tokens=prompt_tokens,
                candidate_tokens=candidate_tokens,
                total_tokens=getattr(usage, "total_token_count", 0)
                or prompt_tokens + candidate_tokens,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                correlation_id=f"{workspace_id}:{conversation_id}"
                if workspace_id
                else conversation_id,
            )

        return await self._with_retries(generate, config, self._timeout_seconds)

    async def generate_response_stream(
        self,
        workspace_id: str,
        agent_id: str,
        conversation_id: str,
        prompt_text: str,
        compiled_prompt: str = "",
        conversation_context: list[dict[str, str]] | None = None,
        runtime_config: dict[str, Any] | None = None,
        knowledge_context: list[str] | None = None,
        tool_definitions: list[dict[str, Any]] | None = None,
    ) -> AsyncGenerator[str]:
        """Stream the response as text deltas; failures are retried only before the first one."""
        contents = self._build_contents(prompt_text, conversation_context)
        system_instruction = self._build_system_instruction(compiled_prompt, knowledge_context)
        config = runtime_config or {}

        async def open_stream(client: Any, model: str) -> tuple[Any, str]:
            stream = await client.aio.models.generate_content_stream(
                model=model,
                contents=contents,
                config=self._build_config(model, system_instruction, config),
            )
            finish_reason = ""
            try:
                async for chunk in stream:
                    if text := _text_of(chunk):
                        return stream, text
                    finish_reason = _finish_reason(chunk) or finish_reason
                raise _no_text_error(finish_reason)
            except BaseException:
                await stream.aclose()
                raise

        stream, text = await self._with_retries(open_stream, config, self._stream_timeout_seconds)
        async with aclosing(stream):
            yield text
            while True:
                try:
                    async with asyncio.timeout(self._stream_timeout_seconds):
                        chunk = await anext(stream, None)
                except TimeoutError as exc:
                    raise LLMTimeoutError("The language model stopped responding") from exc
                except Exception as exc:
                    raise self._to_provider_error(exc) from exc
                if chunk is None:
                    return
                if text := _text_of(chunk):
                    yield text

    async def _with_retries[T](
        self,
        attempt: Callable[[Any, str], Awaitable[T]],
        runtime_config: dict[str, Any],
        attempt_timeout: float,
    ) -> T:
        """Run ``attempt(client, model)`` until it succeeds, fails for good or the time is up."""
        client = await self._get_client()
        deadline = time.monotonic() + self._timeout_seconds
        model = runtime_config.get("model_name") or self._model_name
        if model in self._unavailable_models:
            model = self._model_name
        failures = 0
        while True:
            try:
                async with asyncio.timeout(min(attempt_timeout, deadline - time.monotonic())):
                    return await attempt(client, model)
            except LLMProviderError:
                raise
            except TimeoutError as exc:
                error: LLMProviderError = LLMTimeoutError(
                    "The language model did not respond in time"
                )
                error.__cause__ = exc
            except Exception as exc:
                status = getattr(exc, "code", None)
                if status == 400 and self._is_thinking_error(exc, model):
                    self._always_thinking_models.add(model)
                    continue
                if status == 404 and model != self._model_name:
                    logger.warning(
                        "Gemini model '%s' is not available; using '%s' instead",
                        model,
                        self._model_name,
                    )
                    self._unavailable_models.add(model)
                    model = self._model_name
                    continue
                error = self._to_provider_error(exc)
                error.__cause__ = exc
                if not _is_transient(exc):
                    raise error from exc

            delay = self._retry_delay_seconds * 2**failures
            failures += 1
            if failures > self._max_retries or time.monotonic() + delay >= deadline:
                raise error
            await asyncio.sleep(delay)

    async def _get_client(self) -> Any:
        """Retrieve or lazily initialize the Gemini client."""
        async with self._client_lock:
            if self._client is None:
                if not self._api_key:
                    raise LLMProviderError(
                        "GEMINI_API_KEY environment variable or api_key parameter is required"
                    )
                # Importing the SDK takes seconds, which must not stall other requests.
                self._client = await asyncio.to_thread(_create_client, self._api_key)
            return self._client

    def _build_config(
        self, model: str, system_instruction: str, runtime_config: dict[str, Any]
    ) -> Any:
        from google.genai import types

        max_output_tokens = runtime_config.get("max_output_tokens")
        # Thinking delays the first word by seconds and uses up the output limit, so it is kept
        # as low as the model allows.
        thinking = None
        if model in self._always_thinking_models:
            if max_output_tokens:
                max_output_tokens += _THINKING_HEADROOM_TOKENS
        elif model.startswith("gemini-2.5"):
            thinking = types.ThinkingConfig(thinking_budget=0)
        elif not model.startswith(("gemini-1", "gemini-2.0", "gemma")):
            thinking = types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)

        return types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=runtime_config.get("temperature"),
            max_output_tokens=max_output_tokens,
            thinking_config=thinking,
        )

    def _is_thinking_error(self, exc: Exception, model: str) -> bool:
        return model not in self._always_thinking_models and "think" in str(exc).lower()

    @staticmethod
    def _build_contents(
        prompt_text: str,
        conversation_context: list[dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Build the list of alternating user and model turns Gemini expects."""
        turns = [
            (
                "model" if turn.get("role", "user").lower() in _MODEL_ROLES else "user",
                turn.get("content", ""),
            )
            for turn in conversation_context or []
        ]
        turns.append(("user", prompt_text))

        contents: list[dict[str, Any]] = []
        for role, text in turns:
            if not text.strip():
                continue
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"][0]["text"] += f"\n{text}"
            else:
                contents.append({"role": role, "parts": [{"text": text}]})
        return contents

    @staticmethod
    def _build_system_instruction(
        compiled_prompt: str = "",
        knowledge_context: list[str] | None = None,
    ) -> str:
        """Build combined system instruction string."""
        sections = [compiled_prompt.strip()]
        if knowledge_context:
            knowledge_text = "\n".join(f"- {item}" for item in knowledge_context)
            sections.append(f"=== KNOWLEDGE CONTEXT ===\n{knowledge_text}")
        return "\n\n".join(section for section in sections if section)

    def _to_provider_error(self, exc: Exception) -> LLMProviderError:
        """Log the details and return an error whose message is safe to show to users."""
        details = f"{type(exc).__name__}: {exc}"
        if self._api_key:
            details = details.replace(self._api_key, "***")
        logger.warning("Gemini request failed: %s", details)

        status = getattr(exc, "code", None)
        if status == 429:
            return LLMProviderError("The language model is busy or its quota is used up")
        if status in (401, 403) or "API_KEY_INVALID" in details:
            return LLMProviderError("The language model rejected the API key")
        if _is_transient(exc):
            return LLMProviderError("The language model is temporarily unavailable")
        if status == 404:
            return LLMProviderError("The configured language model does not exist")
        return LLMProviderError("The language model rejected the request")


def _create_client(api_key: str) -> Any:
    from google import genai

    return genai.Client(api_key=api_key)


def _is_transient(exc: Exception) -> bool:
    import httpx

    status = getattr(exc, "code", None)
    if isinstance(status, int):
        return status in _TRANSIENT_STATUS_CODES
    return isinstance(exc, (OSError, httpx.TransportError))


def _text_of(response: Any) -> str:
    """Return the answer text of a response or stream chunk, without thoughts."""
    candidates = getattr(response, "candidates", None) or []
    content = candidates[0].content if candidates else None
    return "".join(
        part.text for part in (content and content.parts) or [] if part.text and not part.thought
    )


def _finish_reason(response: Any) -> str:
    """Return why generation ended or was refused, e.g. 'STOP' or 'SAFETY'."""
    if candidates := getattr(response, "candidates", None):
        reason = candidates[0].finish_reason
    else:
        reason = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
    return str(getattr(reason, "value", reason) or "")


def _no_text_error(finish_reason: str) -> LLMProviderError:
    if finish_reason in ("", "STOP", "MAX_TOKENS"):
        return LLMProviderError(
            f"The language model returned an empty response ({finish_reason or 'no reason given'})"
        )
    return LLMProviderError(f"The language model declined to answer ({finish_reason})")
