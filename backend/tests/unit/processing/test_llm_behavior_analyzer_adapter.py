"""Unit tests for LLMBehaviorAnalyzerAdapter."""

from __future__ import annotations

import asyncio

from processing.infrastructure.adapters.llm_behavior_analyzer_adapter import (
    LLMBehaviorAnalyzerAdapter,
)
from shared.infrastructure.structured_llm import FakeStructuredLLM

MESSAGES = [
    {"id": "m-1", "role": "AGENT", "content": "నమస్కారం, how can I help?"},
    {"id": "m-2", "role": "CUSTOMER", "content": "ఇది చాలా ఖరీదు, too expensive."},
]


def signal(**changes):
    return {
        "message_number": 2,
        "category": "OBJECTION_HANDLING",
        "signal_type": "PRICE_OBJECTION",
        "description": "The customer finds the price too high.",
        "evidence": "చాలా ఖరీదు",
        "confidence": 0.9,
    } | changes


def pattern(**changes):
    return {
        "name": "Price resistance",
        "category": "OBJECTION_HANDLING",
        "description": "Price comes up as the main concern.",
        "signal_numbers": [1],
        "confidence": 0.8,
    } | changes


def analyze(signals, patterns, messages=MESSAGES):
    llm = FakeStructuredLLM(
        lambda prompt, schema: schema.model_validate({"signals": signals, "patterns": patterns})
    )
    result = asyncio.run(LLMBehaviorAnalyzerAdapter(llm).analyze_messages(messages, "conv-1"))
    return *result, llm


def test_findings_refer_to_real_messages():
    [found], [recurring], llm = analyze([signal()], [pattern()])
    assert found.source_message_id == "m-2"
    assert found.evidence_text == "చాలా ఖరీదు"
    assert found.confidence.value == 0.9
    assert list(recurring.sample_signal_ids) == [found.id.value]
    assert list(recurring.conversation_references) == ["conv-1"]
    assert recurring.frequency == 1
    assert "[2] CUSTOMER: ఇది చాలా ఖరీదు, too expensive." in llm.prompts[0]


def test_invalid_model_output_is_corrected_or_dropped():
    signals, patterns, _ = analyze(
        [
            signal(message_number=0),
            signal(message_number=3),
            signal(signal_type=" "),
            signal(evidence="It costs too much", confidence=7, signal_type="X" * 300),
        ],
        [
            pattern(signal_numbers=[1, 2]),
            pattern(name=""),
            pattern(signal_numbers=[4, 4, 99], confidence=-1, name="N" * 300),
        ],
    )
    [found] = signals
    assert found.evidence_text == MESSAGES[1]["content"]
    assert found.confidence.value == 1.0
    assert len(found.signal_type) == 100
    [recurring] = patterns
    assert recurring.frequency == 1
    assert recurring.confidence.value == 0.0
    assert len(recurring.pattern_name) == 255


def test_nothing_found_is_a_valid_result():
    signals, patterns, _ = analyze([], [])
    assert (signals, patterns) == ([], [])


def test_keyword_rules_are_used_when_the_llm_fails(caplog):
    analyzer = LLMBehaviorAnalyzerAdapter(FakeStructuredLLM())
    signals, patterns = asyncio.run(analyzer.analyze_messages(MESSAGES, "conv-1"))
    assert signals
    assert patterns
    assert "keyword rules" in caplog.text
