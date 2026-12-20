from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from test_business_semantics import SESSION_TIME, FakeLocalPredictor
from test_business_semantics_assist import (
    StubAssist,
    _low_confidence_predictor,
)

from app.nlp.assist import validate_proposal
from app.nlp.assist_merge import merge_validated_assist
from app.nlp.labels import BusinessIntent
from app.nlp.local_model import E1LocalNluPredictor
from app.nlp.rule_helpers import RuleParse
from app.nlp.service import SemanticService


def _parse(
    text: str,
    *,
    predictor: Any = None,
    assistant: Any = None,
    revision: int = 1,
) -> Any:
    service = SemanticService(
        local_predictor=predictor or FakeLocalPredictor(),
        assist_parser=assistant,
    )
    return asyncio.run(service.parse(text, session_time=SESSION_TIME, revision=revision))


def test_assist_merge_rebinds_target_kind_and_passenger_segment() -> None:
    text = "小王返程，汉口出发"
    proposal = json.dumps(
        {
            "intents": ["REFUND_TICKET"],
            "fields": [
                {
                    "field": "target_passenger",
                    "raw_text": "小王",
                    "start": 0,
                    "end": 2,
                    "value": "小王",
                },
                {
                    "field": "target_segment",
                    "raw_text": "返程",
                    "start": 2,
                    "end": 4,
                    "value": "RETURN",
                },
                {
                    "field": "origin",
                    "raw_text": "汉口",
                    "start": 5,
                    "end": 7,
                    "value": "汉口",
                },
            ],
        },
        ensure_ascii=False,
    )
    validated = validate_proposal(
        proposal,
        text=text,
        session_time=SESSION_TIME,
        existing_updates=[],
    )
    rules = RuleParse(intents=[BusinessIntent.GENERAL_CHAT], rule_confidence="LOW")
    info, intents, updates, conflicts, missing, _clarification = merge_validated_assist(
        validated,
        text=text,
        revision=4,
        rules=rules,
        intents=list(rules.intents),
        updates=[],
        conflicts=[],
        missing=[],
        clarification=[],
    )
    assert info.status == "APPLIED"
    assert conflicts == []
    assert intents == [BusinessIntent.REFUND_TICKET]
    by_field = {update.field: update for update in updates}
    assert set(by_field) >= {"target_passenger", "target_segment", "origin"}
    for update in updates:
        assert update.revision == 4
        assert update.target.passenger == "小王"
        assert update.target.segment == "RETURN"
    assert by_field["origin"].target.kind == "ORDER"
    assert by_field["target_passenger"].target.kind == "PASSENGER"
    assert by_field["target_segment"].target.kind == "SEGMENT"
    assert "origin" not in missing


@pytest.mark.parametrize(
    ("intent", "expected_kind"),
    [
        ("BOOK_TICKET", "PLAN"),
        ("REFUND_TICKET", "ORDER"),
        ("CHANGE_TICKET", "ORDER"),
    ],
)
def test_low_confidence_assist_transaction_intents_require_confirmation(
    intent: str, expected_kind: str
) -> None:
    text = "明天出发"
    assistant = StubAssist(json.dumps({"intents": [intent], "fields": []}))
    result = _parse(
        text,
        predictor=_low_confidence_predictor(),
        assistant=assistant,
        revision=2,
    )
    assert len(assistant.requests) == 1
    assert result.business_intents == [BusinessIntent(intent)]
    assert result.requires_user_confirmation is True
    assert result.authorized is False
    assert result.assistant.status == "APPLIED"
    update = {item.field: item for item in result.state_updates}["departure_date"]
    assert update.target.kind == expected_kind
    assert update.revision == 2


def test_assist_confirm_with_override_still_invalidates_without_valid_confirm() -> None:
    text = "确认，不过改周一"
    assistant = StubAssist(json.dumps({"intents": ["CONFIRM"], "fields": []}))
    result = _parse(
        text,
        predictor=_low_confidence_predictor(),
        assistant=assistant,
    )
    assert len(assistant.requests) == 1
    assert BusinessIntent.CONFIRM not in result.business_intents
    assert BusinessIntent.MODIFY_TRIP in result.business_intents
    assert result.confirmation_invalidated is True
    assert result.authorized is False

    override = _parse(
        "确认，不过换成周一",
        predictor=_low_confidence_predictor(),
        assistant=assistant,
    )
    assert BusinessIntent.CONFIRM not in override.business_intents
    assert override.confirmation_invalidated is True


def test_missing_model_still_calls_controlled_assist_for_structured_or_complex_input(
    tmp_path: Path,
) -> None:
    predictor = E1LocalNluPredictor(tmp_path / "missing" / "nlp")
    low_input_assistant = StubAssist(json.dumps({"intents": ["SEARCH_TRAIN"], "fields": []}))
    low_result = _parse(
        "明天二等座",
        predictor=predictor,
        assistant=low_input_assistant,
    )
    assert low_result.local_model.status == "MISSING"
    assert len(low_input_assistant.requests) == 1
    assert low_result.assistant.status == "APPLIED"
    assert low_result.degraded is True
    assert "LOCAL_MODEL_MISSING" in low_result.degraded_reasons

    reference_assistant = StubAssist(json.dumps({"intents": [], "fields": []}))
    reference = _parse(
        "它几点到",
        predictor=predictor,
        assistant=reference_assistant,
    )
    assert len(reference_assistant.requests) == 1
    assert reference.assistant.status == "APPLIED"

    conflict_assistant = StubAssist(json.dumps({"intents": [], "fields": []}))
    conflict = _parse(
        "从武汉到武汉，明天的车票",
        predictor=predictor,
        assistant=conflict_assistant,
    )
    assert len(conflict_assistant.requests) == 1
    assert conflict.applied is False
    assert any(item.code == "ORIGIN_DESTINATION_SAME" for item in conflict.conflicts)

    out_of_scope_assistant = StubAssist(json.dumps({"intents": [], "fields": []}))
    out_of_scope = _parse(
        "帮我写一段Python代码",
        predictor=predictor,
        assistant=out_of_scope_assistant,
    )
    assert len(out_of_scope_assistant.requests) == 1
    assert out_of_scope.business_intents == [BusinessIntent.OUT_OF_SCOPE]


def test_missing_model_ordinary_general_input_does_not_trigger_assist(tmp_path: Path) -> None:
    predictor = E1LocalNluPredictor(tmp_path / "missing" / "nlp")
    assistant = StubAssist("{}")
    result = _parse("请回答", predictor=predictor, assistant=assistant)
    assert assistant.requests == []
    assert result.assistant.status == "NOT_NEEDED"
    assert result.local_model.status == "MISSING"
    assert result.degraded is True


def test_failed_model_with_structured_input_triggers_assist_and_missing_without_parser_degrades(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "nlp" / "e1"
    artifact.mkdir(parents=True)
    for name in (
        "labels.json",
        "thresholds.json",
        "metadata.json",
        "heads.safetensors",
        "config.json",
        "tokenizer.json",
    ):
        (artifact / name).write_text("{}", encoding="utf-8")
    assistant = StubAssist(json.dumps({"intents": ["SEARCH_TRAIN"], "fields": []}))
    failed = _parse(
        "明天二等座",
        predictor=E1LocalNluPredictor(tmp_path / "nlp"),
        assistant=assistant,
    )
    assert failed.local_model.status == "FAILED"
    assert len(assistant.requests) == 1
    assert failed.assistant.status == "APPLIED"

    not_configured = _parse(
        "明天二等座",
        predictor=E1LocalNluPredictor(tmp_path / "missing" / "nlp"),
        assistant=None,
    )
    assert not_configured.assistant.status == "NOT_CONFIGURED"
    assert not_configured.degraded is True
    assert "ASSIST_NOT_CONFIGURED" in not_configured.degraded_reasons


@pytest.mark.parametrize(
    ("text", "expected_intent"),
    [
        ("退票多少钱", "ESTIMATE_FEE"),
        ("改签多少钱", "ESTIMATE_FEE"),
    ],
)
def test_fee_price_questions_extract_fee_requested_attribute(
    text: str, expected_intent: str
) -> None:
    result = _parse(text)
    assert result.business_intents == [BusinessIntent(expected_intent)]
    assert result.requested_attributes == ["FEE"]
    attributes = {
        update.field: update
        for update in result.state_updates
        if update.field == "requested_attributes"
    }
    assert attributes["requested_attributes"].value == ["FEE"]
