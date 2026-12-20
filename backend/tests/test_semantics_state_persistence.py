from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient
from run_support import (
    ControlledModel,
    create_conversation,
    parse_sse_text,
    post_message,
    terminal_types,
)
from test_business_semantics import FakeLocalPredictor

from app.agent.semantic_stage import MAX_SEMANTIC_FOCUS_CHARS, semantic_focus_snapshot
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.nlp.schemas import ParseResult
from app.nlp.service import SemanticService


@contextmanager
def _app(
    settings: Settings,
    model: ControlledModel,
    service: SemanticService,
) -> Iterator[tuple[Any, TestClient]]:
    upgrade_database(settings.database_url)
    app = create_app(settings, chat_model=model, semantic_service=service)
    with TestClient(app) as client:
        yield app, client


def test_completed_run_persists_bounded_semantic_result_in_focus_and_memory(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["请确认出发地"])
    service = SemanticService(
        local_predictor=FakeLocalPredictor(
            ("REQUEST_PRICE",), probabilities={"REQUEST_PRICE": 0.99}
        )
    )
    with _app(settings, model, service) as (app, client):
        conversation_id = create_conversation(client, "语义状态持久化")
        with app.state.database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                focus={"existing_focus": "keep"},
                slots={"origin": "武汉"},
                summary="既有摘要",
                result_refs=[{"kind": "plan", "id": "plan-1"}],
            )
        posted = post_message(client, conversation_id, "二等座多少钱")
        run_id = posted["run_id"]
        events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
        assert terminal_types(events) == ["run.completed"]
        messages = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assistant_message_id = messages[-1]["id"]

        detail = client.get(f"/api/conversations/{conversation_id}").json()
        state = detail["state"]
        assert state["revision"] == 3
        assert state["slots"] == {"origin": "武汉"}
        assert state["summary"] == "既有摘要"
        assert state["result_refs"] == [{"kind": "plan", "id": "plan-1"}]
        assert state["focus"]["existing_focus"] == "keep"
        snapshot = state["focus"]["last_semantic_parse"]
        assert snapshot["run_id"] == run_id
        assert snapshot["message_id"] == assistant_message_id
        parsed = snapshot["parse_result"]
        assert parsed["raw_text"] == "二等座多少钱"
        assert parsed["schema_version"]
        assert parsed["conversation_revision"] == 2
        fields = {item["field"]: item for item in parsed["normalized_fields"]}
        assert fields["seat_type"]["value"] == "SECOND_CLASS"
        assert fields["seat_type"]["source"] == "USER_EXPLICIT"
        assert fields["seat_type"]["target"]["kind"] == "PLAN"
        assert fields["seat_type"]["revision"] == 2
        assert fields["requested_attributes"]["value"] == ["PRICE"]
        assert parsed["local_model"]["status"] == "OK"
        assert parsed["assistant"]["status"] == "NOT_NEEDED"
        assert parsed["degraded"] is False
        assert parsed["conflicts"] == []
        assert parsed["missing_fields"] == ["origin", "destination", "departure_date"]

        memory = app.state.run_manager.semantic_result(uuid.UUID(run_id))
        assert memory is not None
        assert memory.raw_text == "二等座多少钱"
        assert memory.conversation_revision == 2


def test_failed_run_without_assistant_keeps_memory_result_and_leaves_state_untouched(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["部分回答"], exception_after=RuntimeError("boom"))
    service = SemanticService(local_predictor=FakeLocalPredictor())
    with _app(settings, model, service) as (app, client):
        conversation_id = create_conversation(client, "失败执行")
        posted = post_message(client, conversation_id, "二等座多少钱")
        run_id = posted["run_id"]
        events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
        assert terminal_types(events) == ["run.failed"]
        detail = client.get(f"/api/conversations/{conversation_id}").json()
        assert detail["state"]["focus"] == {}
        assert detail["state"]["revision"] == 1
        memory = app.state.run_manager.semantic_result(uuid.UUID(run_id))
        assert memory is not None
        assert memory.raw_text == "二等座多少钱"


def test_semantic_focus_snapshot_is_bounded_and_keeps_required_markers() -> None:
    result = ParseResult.model_validate(
        {
            "raw_text": "汉" * 20000,
            "session_time": "2026-12-20T10:00:00+08:00",
            "business_intents": ["SEARCH_TRAIN"],
            "supervisor": {
                "labels": ["REQUEST_TRAIN"],
                "probabilities": {"REQUEST_TRAIN": 0.9},
                "thresholds": {"REQUEST_TRAIN": 0.5},
                "entities": [
                    {"type": "DATE", "start": 0, "end": 20000, "text": "汉" * 20000}
                ],
            },
            "local_model": {"status": "MISSING", "reason": "MODEL_NOT_FOUND"},
            "degraded": True,
            "degraded_reasons": ["LOCAL_MODEL_MISSING"],
            "missing_fields": ["origin"],
            "conflicts": [],
        }
    )
    run_id = uuid.uuid4()
    message_id = uuid.uuid4()
    snapshot = semantic_focus_snapshot(run_id, message_id, result)
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    assert len(encoded) <= MAX_SEMANTIC_FOCUS_CHARS
    assert snapshot["run_id"] == str(run_id)
    assert snapshot["message_id"] == str(message_id)
    parsed = snapshot["parse_result"]
    assert parsed["schema_version"]
    assert parsed["missing_fields"] == ["origin"]
    assert parsed["local_model"]["status"] == "MISSING"
    assert parsed["degraded"] is True
    assert parsed["degraded_reasons"] == ["LOCAL_MODEL_MISSING"]
    assert parsed["raw_text_truncated"] is True


def test_cancelled_run_with_partial_content_persists_semantic_result(settings: Settings) -> None:
    gate = threading.Event()
    model = ControlledModel(chunks=["部分回答", "不应出现"], gate=gate)
    service = SemanticService(local_predictor=FakeLocalPredictor())
    try:
        with _app(settings, model, service) as (app, client):
            app.state.run_manager.cancel_grace_seconds = 0.5
            conversation_id = create_conversation(client, "取消执行")
            posted = post_message(client, conversation_id, "二等座多少钱")
            run_id = posted["run_id"]
            assert model.first_sent.wait(timeout=3)
            response = client.post(f"/api/runs/{run_id}/cancel")
            assert response.status_code == 200
            assert response.json() == {"id": run_id, "status": "CANCELLED"}
            detail = client.get(f"/api/conversations/{conversation_id}").json()
            snapshot = detail["state"]["focus"]["last_semantic_parse"]
            assert snapshot["run_id"] == run_id
            assert snapshot["parse_result"]["raw_text"] == "二等座多少钱"
            assert snapshot["parse_result"]["normalized_fields"]
    finally:
        gate.set()
