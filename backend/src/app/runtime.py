"""
Process-wide runtime: long-lived adapters shared by all requests.

Speech models and API clients are expensive to create, so they are built once here and
passed into the per-request dependency containers.
"""

from __future__ import annotations

import logging
from functools import cached_property
from typing import TYPE_CHECKING, Any

from identity.infrastructure.security.jwt_service import JwtService
from shared.config.settings import Settings
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import Database
from app.registry import HandlerRegistry

if TYPE_CHECKING:
    from agent_runtime.application.services.agent_runtime_service import AgentRuntimeService
    from processing.domain.ports.behavior_analyzer_port import BehaviorAnalyzerPort
    from processing.domain.ports.document_parser_port import DocumentParserPort
    from processing.domain.ports.embedding_port import EmbeddingPort
    from processing.domain.ports.object_storage_port import ObjectStoragePort
    from processing.domain.ports.vector_store_port import VectorStorePort
    from shared.infrastructure.structured_llm import StructuredLLM
    from voice.domain.ports.llm_runtime_port import LLMRuntimePort
    from voice.domain.ports.stt_port import STTPort
    from voice.domain.ports.tts_port import TTSPort

logger = logging.getLogger(__name__)

FAKE_PROVIDERS = ("fake", "mock")


class Runtime:
    """Lazily builds the adapters selected by ``Settings``."""

    def __init__(self, settings: Settings, database: Database) -> None:
        self.settings = settings
        self.database = database

    @cached_property
    def jwt(self) -> JwtService:
        return JwtService(secret_key=self.settings.jwt_secret)

    # ── Speech and language ───────────────────────────────────────────────

    @cached_property
    def stt(self) -> STTPort:
        provider = self.settings.stt_provider
        if provider in ("faster-whisper", "faster_whisper"):
            from voice.infrastructure.adapters.faster_whisper_stt_adapter import (
                FasterWhisperSTTAdapter,
            )

            return FasterWhisperSTTAdapter()
        if provider in FAKE_PROVIDERS:
            from voice.infrastructure.adapters.fake_stt_adapter import FakeSTTAdapter

            return FakeSTTAdapter()
        raise ValueError(f"Unsupported STT_PROVIDER: '{provider}'")

    @cached_property
    def tts(self) -> TTSPort:
        provider = self.settings.tts_provider
        if provider == "piper":
            from voice.infrastructure.adapters.piper_tts_adapter import PiperTTSAdapter

            return PiperTTSAdapter()
        if provider in FAKE_PROVIDERS:
            from voice.infrastructure.adapters.fake_tts_adapter import FakeTTSAdapter

            return FakeTTSAdapter()
        raise ValueError(f"Unsupported TTS_PROVIDER: '{provider}'")

    @cached_property
    def llm(self) -> LLMRuntimePort:
        from shared.config.settings import resolve_llm_adapter

        return resolve_llm_adapter(self.settings)

    @cached_property
    def structured_llm(self) -> StructuredLLM:
        from shared.infrastructure.structured_llm import FakeStructuredLLM, GeminiStructuredLLM

        if self.settings.llm_provider in FAKE_PROVIDERS:
            return FakeStructuredLLM()
        return GeminiStructuredLLM(self.settings.gemini_api_key, self.settings.analysis_model)

    # ── Documents and retrieval ───────────────────────────────────────────

    @cached_property
    def object_storage(self) -> ObjectStoragePort:
        from processing.infrastructure.adapters.filesystem_object_storage_adapter import (
            FilesystemObjectStorageAdapter,
        )

        return FilesystemObjectStorageAdapter(root=self.settings.storage_dir)

    @cached_property
    def document_parser(self) -> DocumentParserPort:
        from processing.infrastructure.adapters.document_parser_adapter import (
            DocumentParserAdapter,
        )

        return DocumentParserAdapter()

    @cached_property
    def embeddings(self) -> EmbeddingPort:
        if self.settings.embedding_provider in FAKE_PROVIDERS:
            from processing.infrastructure.adapters.embedding_adapter import EmbeddingAdapter

            return EmbeddingAdapter()
        from processing.infrastructure.adapters.gemini_embedding_adapter import (
            GeminiEmbeddingAdapter,
        )

        return GeminiEmbeddingAdapter(
            api_key=self.settings.gemini_api_key,
            model=self.settings.embedding_model,
        )

    @cached_property
    def vector_store(self) -> VectorStorePort:
        if not self.settings.qdrant_url:
            from processing.infrastructure.adapters.vector_store_adapter import VectorStoreAdapter

            logger.warning(
                "QDRANT_URL is not set: the document search index is kept in memory and lost on "
                "restart"
            )
            return VectorStoreAdapter()
        from processing.infrastructure.adapters.qdrant_vector_store_adapter import (
            QdrantVectorStoreAdapter,
        )

        return QdrantVectorStoreAdapter(
            url=self.settings.qdrant_url, api_key=self.settings.qdrant_api_key or None
        )

    @cached_property
    def behavior_analyzer(self) -> BehaviorAnalyzerPort:
        if self.settings.llm_provider in FAKE_PROVIDERS:
            from processing.infrastructure.adapters.deterministic_behavior_analyzer_adapter import (
                DeterministicBehaviorAnalyzerAdapter,
            )

            return DeterministicBehaviorAnalyzerAdapter()
        from processing.infrastructure.adapters.llm_behavior_analyzer_adapter import (
            LLMBehaviorAnalyzerAdapter,
        )

        return LLMBehaviorAnalyzerAdapter(self.structured_llm)

    # ── Per-session services ──────────────────────────────────────────────

    def agent_runtime_service(self, session: AsyncSession) -> AgentRuntimeService:
        """Agent runtime reading agents, prompts, history and knowledge from real storage."""
        from agent_runtime.bootstrap.dependency_injection import AgentRuntimeContainer
        from agent_runtime.infrastructure.adapters.sql_agent_config_reader_adapter import (
            SqlAgentConfigReaderAdapter,
        )
        from agent_runtime.infrastructure.adapters.sql_conversation_context_adapter import (
            SqlConversationContextAdapter,
        )
        from agent_runtime.infrastructure.adapters.sql_published_prompt_reader_adapter import (
            SqlPublishedPromptReaderAdapter,
        )
        from agent_runtime.infrastructure.adapters.vector_knowledge_retrieval_adapter import (
            VectorKnowledgeRetrievalAdapter,
        )

        return AgentRuntimeContainer(
            agent_config_port=SqlAgentConfigReaderAdapter(session),
            published_prompt_port=SqlPublishedPromptReaderAdapter(session),
            conversation_context_port=SqlConversationContextAdapter(session),
            knowledge_retrieval_port=VectorKnowledgeRetrievalAdapter(
                embedding_port=self.embeddings, vector_store_port=self.vector_store
            ),
            llm_runtime_port=self.llm,
        ).runtime_service

    async def close(self) -> None:
        """Release network clients that were actually created."""
        for name in ("vector_store", "embeddings", "llm"):
            adapter: Any = self.__dict__.get(name)
            close = getattr(adapter, "close", None)
            if close is not None:
                await close()


def build_registry(runtime: Runtime) -> HandlerRegistry:
    """Register the handlers of every bounded context."""
    from agent.bootstrap.dependency_injection import AgentContainer
    from conversation.bootstrap.dependency_injection import ConversationContainer
    from identity.bootstrap.dependency_injection import IdentityContainer
    from knowledge.bootstrap.dependency_injection import KnowledgeContainer
    from organization.bootstrap.dependency_injection import OrganizationContainer
    from playbook.bootstrap.dependency_injection import PlaybookContainer
    from processing.bootstrap.dependency_injection import ProcessingContainer
    from prompt.bootstrap.dependency_injection import PromptContainer
    from voice.bootstrap.dependency_injection import VoiceContainer

    registry = HandlerRegistry()
    registry.register_container(
        IdentityContainer,
        lambda session: IdentityContainer(session, jwt_secret=runtime.settings.jwt_secret),
    )
    registry.register_container(OrganizationContainer, OrganizationContainer)
    registry.register_container(AgentContainer, AgentContainer)
    registry.register_container(PlaybookContainer, PlaybookContainer)
    registry.register_container(PromptContainer, PromptContainer)
    registry.register_container(ConversationContainer, ConversationContainer)
    registry.register_container(KnowledgeContainer, KnowledgeContainer)
    registry.register_container(
        ProcessingContainer,
        lambda session: ProcessingContainer(
            session,
            object_storage_port=runtime.object_storage,
            parser_port=runtime.document_parser,
            embedding_port=runtime.embeddings,
            vector_store_port=runtime.vector_store,
            behavior_analyzer_port=runtime.behavior_analyzer,
        ),
    )
    registry.register_container(
        VoiceContainer,
        lambda session: VoiceContainer(
            session,
            stt_port=runtime.stt,
            tts_port=runtime.tts,
            llm_runtime_port=runtime.llm,
        ),
    )
    return registry
