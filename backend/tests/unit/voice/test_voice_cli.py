"""Tests running the voice CLIs with fake providers."""

from __future__ import annotations

import sys

import pytest
from voice.cli import run_multi_turn_voice_turn, run_voice_turn
from voice.domain.services.wav import pcm_to_wav, wav_duration_seconds

FAKE = ["--stt-provider", "fake", "--provider", "fake"]


def run(module, monkeypatch, *arguments) -> int:
    monkeypatch.setattr(sys, "argv", ["voice-cli", *map(str, arguments)])
    with pytest.raises(SystemExit) as finished:
        module.main()
    return finished.value.code


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "speech.wav"
    path.write_bytes(pcm_to_wav(b"What does it cost?"))
    return path


def test_single_turn(monkeypatch, capsys, tmp_path, recording):
    output = tmp_path / "out" / "answer.wav"
    assert run(run_voice_turn, monkeypatch, "-i", recording, "-o", output, *FAKE) == 0
    printed = capsys.readouterr().out
    assert 'User Transcript     : "What does it cost?"' in printed
    assert "pricing" in printed
    assert wav_duration_seconds(output.read_bytes()) > 0


def test_several_turns(monkeypatch, capsys, tmp_path, recording):
    options = ["-i", recording, "--turns", "3", "--output-prefix", tmp_path / "turn_"]
    assert run(run_multi_turn_voice_turn, monkeypatch, *options, *FAKE) == 0
    assert "Total Turns    : 3" in capsys.readouterr().out
    assert len(list(tmp_path.glob("turn_*_response.wav"))) == 3


@pytest.mark.parametrize("module", [run_voice_turn, run_multi_turn_voice_turn])
def test_problems_end_with_an_explanation(module, monkeypatch, capsys, recording, tmp_path):
    assert run(module, monkeypatch, "-i", tmp_path / "missing.wav", *FAKE) == 1
    assert "Cannot read input audio file" in capsys.readouterr().out
    assert run(module, monkeypatch, "-i", recording, "--language", "fr-FR", *FAKE) == 1
    assert "UNSUPPORTED_LANGUAGE" in capsys.readouterr().out


def test_unconfigured_language_model(monkeypatch, capsys, recording):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    options = ["-i", recording, "--stt-provider", "fake", "--provider", "piper"]
    assert run(run_voice_turn, monkeypatch, *options) == 1
    assert "Configuration Error" in capsys.readouterr().out
