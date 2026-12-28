"""
Setup shared by the voice CLIs: a pipeline with a development agent and in-memory history.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agent_runtime.application.dto.agent_runtime_dto import (
    AgentConfigDTO,
    PublishedPromptDTO,
)
from agent_runtime.bootstrap.dependency_injection import AgentRuntimeContainer
from agent_runtime.infrastructure.adapters.fake_agent_config_reader_adapter import (
    FakeAgentConfigReaderAdapter,
)
from agent_runtime.infrastructure.adapters.fake_published_prompt_reader_adapter import (
    FakePublishedPromptReaderAdapter,
)
from shared.config.settings import resolve_llm_adapter, settings

from voice.application.services.voice_agent_pipeline import VoiceAgentPipeline
from voice.domain.ports.llm_runtime_port import LLMRuntimePort
from voice.domain.ports.stt_port import STTPort
from voice.domain.ports.tts_port import TTSPort
from voice.infrastructure.adapters.fake_llm_runtime_adapter import (
    FakeLLMRuntimeAdapter,
)
from voice.infrastructure.adapters.fake_stt_adapter import FakeSTTAdapter
from voice.infrastructure.adapters.fake_tts_adapter import FakeTTSAdapter
from voice.infrastructure.adapters.faster_whisper_stt_adapter import (
    FasterWhisperSTTAdapter,
)
from voice.infrastructure.adapters.in_memory_conversation_adapter import (
    InMemoryConversationAdapter,
)
from voice.infrastructure.adapters.local_tts_adapter import LocalTTSAdapter
from voice.infrastructure.adapters.local_whisper_stt_adapter import (
    LocalWhisperSTTAdapter,
)
from voice.infrastructure.adapters.piper_tts_adapter import PiperTTSAdapter


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the options that select the conversation and the providers."""
    parser.add_argument(
        "--audio-path", "-i", default="sample_input.wav", help="Path to input audio file"
    )
    parser.add_argument("--agent-id", "-a", default="agent-1", help="Target Agent ID")
    parser.add_argument("--conversation-id", "-c", default="conv-1", help="Conversation ID")
    parser.add_argument("--workspace-id", "-w", default="ws-1", help="Owning Workspace ID")
    parser.add_argument(
        "--language", "-l", default="auto", help="Language ('auto', 'en-IN', 'te-IN')"
    )
    parser.add_argument(
        "--stt-provider", default="", help="STT provider ('faster-whisper', 'local', 'fake')"
    )
    parser.add_argument(
        "--provider", "-p", default="", help="TTS provider ('piper', 'local', 'fake')"
    )
    parser.add_argument("--whisper-model", default="", help="Model size for STT provider 'local'")
    parser.add_argument(
        "--whisper-model-path", default="", help="Path to local faster-whisper model directory"
    )
    parser.add_argument("--piper-model", default="", help="Path to an English Piper model (.onnx)")
    parser.add_argument("--voice-id", default="default", help="Voice for TTS provider 'local'")


def create_pipeline(args: argparse.Namespace) -> VoiceAgentPipeline:
    """Build the pipeline for the chosen providers.

    Raises:
        ValueError: If the language model is not configured.
    """
    stt_provider = (args.stt_provider or settings.stt_provider).lower()
    tts_provider = (args.provider or settings.tts_provider).lower()

    stt: STTPort
    if stt_provider in ("faster-whisper", "faster_whisper"):
        stt = FasterWhisperSTTAdapter(model_path=args.whisper_model_path)
    elif stt_provider in ("local", "whisper"):
        stt = LocalWhisperSTTAdapter(model_name=args.whisper_model or settings.whisper_model)
    else:
        stt = FakeSTTAdapter()

    tts: TTSPort
    if tts_provider == "piper":
        tts = PiperTTSAdapter(model_path=args.piper_model)
    elif tts_provider == "local":
        tts = LocalTTSAdapter(voice_id=args.voice_id)
    else:
        tts = FakeTTSAdapter()

    llm: LLMRuntimePort
    if stt_provider == tts_provider == "fake":
        llm = FakeLLMRuntimeAdapter()
    else:
        llm = resolve_llm_adapter(settings)

    print(f"  STT Provider     : {stt_provider}")
    print(f"  TTS Provider     : {tts_provider}")
    print(f"  LLM Provider     : {type(llm).__name__}")

    history = InMemoryConversationAdapter()
    runtime = AgentRuntimeContainer(
        agent_config_port=FakeAgentConfigReaderAdapter(
            [
                AgentConfigDTO(
                    agent_id=args.agent_id,
                    workspace_id=args.workspace_id,
                    name="Dev Voice Agent",
                    is_active=True,
                    model_name=settings.gemini_model,
                )
            ]
        ),
        published_prompt_port=FakePublishedPromptReaderAdapter(
            [
                PublishedPromptDTO(
                    prompt_id="prompt-dev",
                    agent_id=args.agent_id,
                    workspace_id=args.workspace_id,
                    version=1,
                    compiled_template="You are a helpful voice AI agent.",
                    is_published=True,
                )
            ]
        ),
        conversation_context_port=history,
        llm_runtime_port=llm,
    ).runtime_service
    return VoiceAgentPipeline(
        stt_port=stt,
        agent_runtime_service=runtime,
        tts_port=tts,
        conversation_port=history,
    )


def read_input(path: str) -> bytes | None:
    """Return the recording, or explain what is missing."""
    try:
        return Path(path).read_bytes()
    except OSError as err:
        print(f"\n[ERROR] Cannot read input audio file '{path}': {err.strerror}")
        return None


def use_utf8_output() -> None:
    """Telugu cannot be printed in the default code page of a Windows console."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
