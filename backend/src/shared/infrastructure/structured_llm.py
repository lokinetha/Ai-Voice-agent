"""
Structured (JSON) generation helper shared by contexts that need typed LLM output.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)


class StructuredLLMError(Exception):
    """Raised when typed output could not be produced.

    ``retryable`` is False when the same request would fail again, e.g. with an invalid key.
    """

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


def _is_retryable(exc: Exception) -> bool:
    """Tell an overload or a network problem from a request that can never succeed."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code in (408, 429) or code >= 500
    return isinstance(exc, (httpx.TransportError, OSError))


class StructuredLLM(Protocol):
    """Port producing a validated pydantic model from a prompt."""

    async def generate[M: BaseModel](
        self, prompt: str, schema: type[M], *, system: str = "", temperature: float = 0.2
    ) -> M: ...


class GeminiStructuredLLM:
    """Gemini implementation using schema-constrained JSON output."""

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout_seconds: float = 90.0,
        max_attempts: int = 3,
        client: Any | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_seconds
        self._max_attempts = max_attempts
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self._api_key)
        return self._client

    async def generate[M: BaseModel](
        self, prompt: str, schema: type[M], *, system: str = "", temperature: float = 0.2
    ) -> M:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=temperature,
            response_mime_type="application/json",
            response_schema=schema,
        )
        last_error = "no attempts made"
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = await asyncio.wait_for(
                    self._get_client().aio.models.generate_content(
                        model=self._model, contents=prompt, config=config
                    ),
                    timeout=self._timeout,
                )
                return schema.model_validate_json(response.text or "")
            except (TimeoutError, ValidationError) as exc:
                last_error = f"{type(exc).__name__}"
            except Exception as exc:
                last_error = str(exc).replace(self._api_key, "***") if self._api_key else str(exc)
                if not _is_retryable(exc):
                    raise StructuredLLMError(last_error, retryable=False) from None
            logger.warning("Structured generation attempt %d failed: %s", attempt, last_error)
            if attempt < self._max_attempts:
                await asyncio.sleep(2 ** (attempt - 1))
        raise StructuredLLMError(last_error)


class FakeStructuredLLM:
    """Deterministic test double: returns whatever ``responder(prompt, schema)`` builds."""

    def __init__(self, responder: Callable[[str, type[BaseModel]], BaseModel] | None = None) -> None:
        self.responder = responder
        self.prompts: list[str] = []

    async def generate[M: BaseModel](
        self, prompt: str, schema: type[M], *, system: str = "", temperature: float = 0.2
    ) -> M:
        self.prompts.append(prompt)
        if self.responder is None:
            raise StructuredLLMError(
                "No structured LLM is configured (LLM_PROVIDER=fake)", retryable=False
            )
        return schema.model_validate(self.responder(prompt, schema).model_dump())
