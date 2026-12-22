from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy import text as sql_text
from test_business_semantics import FakeLocalPredictor

from app.conversation.models import ConversationState
from app.conversation.state import update_conversation_state
from app.conversation.state_models import TrackedSlot, WorkingMemory
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.nlp.local_model import (
    LocalEntity,
    LocalModelInferenceError,
    LocalModelMissingError,
    LocalPrediction,
)
from app.nlp.service import SemanticService


class _EmptyScoresPredictor:
    def predict(self, text: str) -> LocalPrediction:
        return LocalPrediction(
            intent_labels=("GENERAL",),
            probabilities={},
            thresholds={},
            entities=(),
            input_token_count=None,
        )


@contextmanager
def _app(
    settings: Settings, predictor: Any, *, assist_parser: Any = None
) -> Iterator[tuple[Database, TestClient]]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    app = create_app(
        settings,
        database=database,
        semantic_service=SemanticService(
            local_predictor=predictor,
            assist_parser=assist_parser,
        ),
    )
    with TestClient(app) as client:
        try:
            yield database, client
        finally:
            database.dispose()


def _counts(database: Database) -> dict[str, int]:
    with database.session() as session:
        return {
            table: int(
                session.execute(sql_text(f"SELECT COUNT(*) FROM {table}")).scalar_one()
            )
            for table in ("conversations", "messages", "agent_runs", "tool_executions")
        }


def test_nlp_preview_returns_real_prediction_spans_and_confidences(
    settings: Settings,
) -> None:
    text = "明天从武汉到上海"
    predictor = FakeLocalPredictor(
        ("INFORM_CONSTRAINT", "REQUEST_TRAIN"),
        probabilities={"INFORM_CONSTRAINT": 0.97, "REQUEST_TRAIN": 0.91},
        entities=(
            LocalEntity("DEPARTURE", 3, 5, "武汉"),
            LocalEntity("DESTINATION", 6, 8, "上海"),
        ),
    )
    with _app(settings, predictor) as (database, client):
        before = _counts(database)
        response = client.get("/api/lab/nlp/parse", params={"text": text})
        after = _counts(database)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == text
    assert body["mode"] == "PREDICTED"
    assert body["real_prediction"] is True
    assert body["rule_demo"] is False
    assert body["model"]["status"] == "OK"
    assert body["model"]["execution"] == "PREDICTED"
    assert body["model"]["ran"] is True
    assert body["model_intents"] == ["INFORM_CONSTRAINT", "REQUEST_TRAIN"]
    assert "SEARCH_TRAIN" in body["business_intents"]
    assert body["confidences"]["INFORM_CONSTRAINT"] == pytest.approx(0.97)
    assert body["confidences"]["REQUEST_TRAIN"] == pytest.approx(0.91)
    assert body["thresholds"] is not None
    assert body["entities"] == [
        {"type": "DEPARTURE", "start": 3, "end": 5, "text": "武汉"},
        {"type": "DESTINATION", "start": 6, "end": 8, "text": "上海"},
    ]
    for entity in body["entities"]:
        assert text[entity["start"] : entity["end"]] == entity["text"]
    slots = {item["field"]: item for item in body["slots"]}
    assert slots["origin"]["value"]["name"] == "武汉"
    assert slots["destination"]["value"]["name"] == "上海"
    for item in body["slots"]:
        if item["start"] is not None and item["end"] is not None:
            assert 0 <= item["start"] <= item["end"] <= len(text)
            assert text[item["start"] : item["end"]] == item["raw_text"]
    assert body["previous_state_available"] is False
    fields = {item["field"] for item in body["state_diff"]}
    assert {"origin", "destination", "departure_date"} <= fields
    for item in body["state_diff"]:
        assert item["previous_value"] is None
        assert item["changed"] is True
    assert before == after
    assert predictor.calls == 1


def test_nlp_preview_marks_rule_only_when_model_missing_without_fake_confidence(
    settings: Settings,
) -> None:
    text = "明天从武汉到上海的高铁票有哪些"
    predictor = FakeLocalPredictor(error=LocalModelMissingError("MODEL_NOT_FOUND"))
    with _app(settings, predictor) as (_database, client):
        response = client.get("/api/lab/nlp/parse", params={"text": text})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode"] == "RULE_ONLY"
    assert body["real_prediction"] is False
    assert body["rule_demo"] is True
    assert body["model"]["status"] == "MISSING"
    assert body["model"]["execution"] == "NOT_RUN"
    assert body["model"]["ran"] is False
    assert body["model"]["degraded"] is True
    assert body["degraded"] is True
    assert "LOCAL_MODEL_MISSING" in body["degraded_reasons"]
    assert body["confidences"] is None
    assert body["thresholds"] is None
    assert body["model_intents"] == []
    assert body["entities"] == []
    assert "SEARCH_TRAIN" in body["business_intents"]
    slots = {item["field"]: item for item in body["slots"]}
    assert slots["origin"]["value"]["name"] == "武汉"
    assert slots["origin"]["raw_text"] == "武汉"
    assert text[slots["origin"]["start"] : slots["origin"]["end"]] == "武汉"


def test_nlp_preview_marks_degraded_when_model_fails_and_omits_absent_probabilities(
    settings: Settings,
) -> None:
    text = "二等座多少钱"
    predictor = FakeLocalPredictor(error=LocalModelInferenceError("INFERENCE_ERROR"))
    with _app(settings, predictor) as (_database, client):
        failed = client.get("/api/lab/nlp/parse", params={"text": text})
    assert failed.status_code == 200, failed.text
    body = failed.json()
    assert body["mode"] == "DEGRADED"
    assert body["real_prediction"] is False
    assert body["rule_demo"] is True
    assert body["model"]["status"] == "FAILED"
    assert body["model"]["execution"] == "DEGRADED"
    assert body["model"]["reason"] == "INFERENCE_ERROR"
    assert body["entities"] == []
    assert body["confidences"] is None

    with _app(settings, _EmptyScoresPredictor()) as (_database, client):
        empty = client.get("/api/lab/nlp/parse", params={"text": text})
    assert empty.status_code == 200, empty.text
    empty_body = empty.json()
    assert empty_body["mode"] == "PREDICTED"
    assert empty_body["real_prediction"] is True
    assert empty_body["confidences"] is None
    assert empty_body["thresholds"] is None
    assert empty_body["model_intents"] == ["GENERAL"]


def test_nlp_preview_state_diff_uses_previous_conversation_state_and_stays_read_only(
    settings: Settings,
) -> None:
    predictor = FakeLocalPredictor(("INFORM_CONSTRAINT", "REQUEST_TRAIN"))
    with _app(settings, predictor) as (database, client):
        created = client.post("/api/conversations", json={"title": "状态差异"})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        with database.session() as session:
            row = session.scalar(
                select(ConversationState).where(
                    ConversationState.conversation_id == uuid.UUID(conversation_id)
                )
            )
            assert row is not None
            working = WorkingMemory(
                turn=1,
                slots={
                    "PLAN": {
                        "origin": TrackedSlot(
                            field="origin",
                            value="武汉",
                            source="USER_EXPLICIT",
                            priority=50,
                            turn=1,
                            raw_text="武汉",
                            target="PLAN",
                        )
                    }
                },
            )
            update_conversation_state(
                session,
                row.conversation_id,
                focus={"working_memory": working.model_dump(mode="json")},
            )
        before_state = client.get(f"/api/conversations/{conversation_id}").json()["state"]
        before_counts = _counts(database)
        response = client.get(
            "/api/lab/nlp/parse",
            params={"text": "明天从上海到杭州，两个人", "conversation_id": conversation_id},
        )
        after_state = client.get(f"/api/conversations/{conversation_id}").json()["state"]
        after_counts = _counts(database)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["previous_state_available"] is True
    diff = {(item["object_key"], item["field"]): item for item in body["state_diff"]}
    origin = diff[("PLAN", "origin")]
    assert origin["previous_value"] == "武汉"
    assert origin["current_value"]["name"] == "上海"
    assert origin["changed"] is True
    changes = [
        item
        for item in body["state_diff"]
        if item["previous_value"] != item["current_value"]
    ]
    assert changes
    assert after_state == before_state
    assert after_counts == before_counts

    with _app(settings, predictor) as (_database, client):
        missing = client.get(
            "/api/lab/nlp/parse",
            params={"text": "你好", "conversation_id": "00000000-0000-0000-0000-000000000000"},
        )
        blank = client.get("/api/lab/nlp/parse", params={"text": "   "})
        too_long = client.get("/api/lab/nlp/parse", params={"text": "字" * 2001})
    assert missing.status_code == 404
    assert blank.status_code == 422
    assert too_long.status_code == 422


def test_nlp_preview_never_calls_configured_assist_but_standard_parse_keeps_it(
    settings: Settings,
) -> None:
    class _RecordingAssist:
        def __init__(self) -> None:
            self.requests: list[Any] = []

        async def propose(self, request: Any) -> str:
            self.requests.append(request)
            return '{"intents": [], "fields": []}'

    assist = _RecordingAssist()
    predictor = FakeLocalPredictor(("GENERAL",))
    text = "把它改到明天"
    with _app(settings, predictor, assist_parser=assist) as (_database, client):
        response = client.get("/api/lab/nlp/parse", params={"text": text})
    assert response.status_code == 200, response.text
    body = response.json()
    assert assist.requests == []
    assert body["assistant"]["status"] == "NOT_NEEDED"
    assert body["text"] == text
    assert body["model"]["status"] == "OK"
    assert body["degraded"] is False

    service = SemanticService(local_predictor=predictor, assist_parser=assist)
    result = asyncio.run(
        service.parse(text, session_time=datetime(2026, 12, 20, 10, 0))
    )
    assert len(assist.requests) == 1
    assert result.assistant.status == "APPLIED"
