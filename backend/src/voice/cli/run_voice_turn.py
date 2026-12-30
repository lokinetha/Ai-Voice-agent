"""
Local Development CLI Entry Point for running an End-to-End Voice Turn.

Usage:
    python -m voice.cli.run_voice_turn --audio-path sample.wav --language te-IN --stt-provider faster-whisper --provider piper
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from voice.application.dto.voice_pipeline_dto import VoiceTurnInput, VoiceTurnResult
from voice.cli.dev_pipeline import (
    add_common_arguments,
    create_pipeline,
    read_input,
    use_utf8_output,
)


def print_turn(turn: VoiceTurnResult) -> None:
    """Print the outcome of one turn."""
    print(f"  Detected Language   : {turn.detected_language}")
    print(f'  User Transcript     : "{turn.transcript}"')
    print(f'  Agent Response Text : "{turn.agent_response_text}"')
    print(f"  Output Audio File   : {turn.output_audio_path}")
    print(f"  STT Latency         : {turn.stt_latency_ms} ms")
    print(f"  LLM Latency         : {turn.llm_latency_ms} ms")
    print(f"  TTS Latency         : {turn.tts_latency_ms} ms")
    print(f"  Total Turn Latency  : {turn.total_latency_ms} ms")


async def main_async(args: argparse.Namespace) -> int:
    """Asynchronous CLI main runner."""
    use_utf8_output()
    print("Local Voice Agent Pipeline Runner")
    print(f"  Input Audio File : {args.audio_path}")
    print(f"  Language Option  : {args.language}")

    audio = read_input(args.audio_path)
    if audio is None:
        return 1
    try:
        pipeline = create_pipeline(args)
    except ValueError as err:
        print(f"\n[ERROR] Configuration Error: {err}")
        return 1

    result = await pipeline.execute_voice_turn(
        VoiceTurnInput(
            workspace_id=args.workspace_id,
            agent_id=args.agent_id,
            conversation_id=args.conversation_id,
            audio_bytes=audio,
            output_audio_path=args.output_audio,
            voice_id=args.voice_id,
            language=args.language,
        )
    )
    if result.is_failure:
        print(f"\n[ERROR] Voice turn failed: {result.error.code}: {result.error.message}")
        return 1

    print("\nExecution Summary")
    print_turn(result.value)
    return 0


def main() -> None:
    """CLI Entry point parser."""
    parser = argparse.ArgumentParser(
        description="Run local end-to-end Voice Agent Turn pipeline."
    )
    add_common_arguments(parser)
    parser.add_argument(
        "--output-audio",
        "-o",
        default="output_response.wav",
        help="File path to save output synthesized speech audio",
    )
    sys.exit(asyncio.run(main_async(parser.parse_args())))


if __name__ == "__main__":
    main()
