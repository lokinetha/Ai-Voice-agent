"""
Local Development CLI Entry Point for running a Multi-Turn Voice Conversation.

Usage:
    python -m voice.cli.run_multi_turn_voice_turn --audio-path sample_input.wav --turns 2 --language en-IN
    python -m voice.cli.run_multi_turn_voice_turn --audio-path telugu_input.wav --turns 2 --language te-IN
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from voice.application.dto.voice_pipeline_dto import VoiceTurnInput
from voice.application.services.multi_turn_voice_pipeline import (
    MultiTurnVoicePipeline,
)
from voice.cli.dev_pipeline import (
    add_common_arguments,
    create_pipeline,
    read_input,
    use_utf8_output,
)
from voice.cli.run_voice_turn import print_turn


async def main_async(args: argparse.Namespace) -> int:
    """Asynchronous CLI multi-turn runner."""
    use_utf8_output()
    print("Local Multi-Turn Voice Agent Pipeline Runner")
    print(f"  Input Audio File : {args.audio_path}")
    print(f"  Language Option  : {args.language}")
    print(f"  Requested Turns  : {args.turns}")

    audio = read_input(args.audio_path)
    if audio is None:
        return 1
    try:
        pipeline = create_pipeline(args)
    except ValueError as err:
        print(f"\n[ERROR] Configuration Error: {err}")
        return 1

    result = await MultiTurnVoicePipeline(pipeline).execute_multi_turn_conversation(
        workspace_id=args.workspace_id,
        agent_id=args.agent_id,
        conversation_id=args.conversation_id,
        turn_inputs=[
            VoiceTurnInput(
                workspace_id=args.workspace_id,
                agent_id=args.agent_id,
                conversation_id=args.conversation_id,
                audio_bytes=audio,
                output_audio_path=f"{args.output_prefix}{number}_response.wav",
                voice_id=args.voice_id,
                language=args.language,
            )
            for number in range(1, args.turns + 1)
        ],
    )
    if result.is_failure:
        print(f"\n[ERROR] Conversation failed: {result.error.code}: {result.error.message}")
        return 1

    print("\nExecution Summary")
    print(f"  Total Turns    : {result.value.total_turns}")
    print(f"  Total Duration : {result.value.total_duration_ms} ms")
    for number, turn in enumerate(result.value.turn_results, start=1):
        print(f"\nTurn #{number}")
        print_turn(turn)
    return 0


def main() -> None:
    """CLI Entry point parser."""
    parser = argparse.ArgumentParser(
        description="Run local multi-turn end-to-end Voice Agent Turn pipeline."
    )
    add_common_arguments(parser)
    parser.add_argument(
        "--turns", "-t", type=int, default=2, help="Number of sequential voice turns to execute"
    )
    parser.add_argument(
        "--output-prefix",
        default="turn_",
        help="Beginning of the names of the output audio files, e.g. 'out/turn_'",
    )
    sys.exit(asyncio.run(main_async(parser.parse_args())))


if __name__ == "__main__":
    main()
