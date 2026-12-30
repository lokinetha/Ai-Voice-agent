"""
AgentDefaults: what this deployment actually runs, used for every new Agent.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.config.settings import Settings
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import Language


@dataclass(frozen=True)
class AgentDefaults:
    """Model and languages resolved from the deployment's Settings."""

    llm_model: str
    language: str
    supported_languages: tuple[str, ...]

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentDefaults:
        return cls(
            llm_model=settings.gemini_model,
            language=settings.default_language,
            supported_languages=tuple(settings.supported_languages),
        )

    def resolve_language(self, code: str | None) -> Result[Language]:
        """Validate a language code; ``None`` means the deployment's default language.

        Regions are interchangeable (en-US is spoken by the en-IN voice), languages are not.
        """
        try:
            language = Language(code if code is not None else self.language)
        except ValueError as err:
            return Result.fail(Error("VALIDATION_ERROR", str(err)))
        if language.code[:2] not in {supported[:2] for supported in self.supported_languages}:
            return Result.fail(
                Error(
                    "UNSUPPORTED_LANGUAGE",
                    f"Language '{language.code}' is not supported. "
                    f"Supported languages: {', '.join(self.supported_languages)}",
                )
            )
        return Result.ok(language)
