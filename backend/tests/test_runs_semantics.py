from __future__ import annotations

import asyncio
import json
import threading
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
from test_business_semantics_assist import (
    SECRET,
    _AssistMockServer,
    _low_confidence_predictor,
)

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app
from app.nlp.assist import DeepSeekSemanticAssist
from app.nlp.service import SemanticService


@contextmanager
def _app_with_semantic(
    settings: Settings,
    model: ControllableModel,
    semantic_service: Any = None,
) -> Iterator[tuple[Any, TestClient]]:
    upgrade_database(settings.database_url)
    app = create_app(settings, chat_model=model, semantic_service=semantic_service)
    with TestClient(app) as client:
        yield app, client


ControllableModel = ControlledModel


def _semantic_payload(system_content: str) -> dict[str, Any]:
    marker = "【本轮业务语义解析"
    assert marker in system_content
    rest = system_content[system_content.index(marker):]
    json_text = rest.split("\n", 1)[1].strip()
    return dict(json.loads(json_text))


def test_unified_entry_injects_structured_semantic_context_and_keeps_events(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["请", "确认出发地"])
    service = SemanticService(
        local_predictor=FakeLocalPredictor(
            ("REQUEST_PRICE",), probabilities={"REQUEST_PRICE": 0.99}
        )
    )
    with _app_with_semantic(settings, model, service) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "二等座多少钱")
        run_id = posted["run_id"]
        response = client.get(f"/api/runs/{run_id}/events")
        events = parse_sse_text(response.text)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert terminal_types(events) == ["run.completed"]
        assert len(model.calls) == 1
        sent = model.calls[0]
        assert [item.role for item in sent] == ["system", "user"]
        assert "中文铁路" in sent[0].content
        assert sent[1].content == "二等座多少钱"
        payload = _semantic_payload(sent[0].content)
        assert payload["business_intents"] == ["SEARCH_TRAIN"]
        assert payload["authorized"] is False
        assert payload["requires_backend_validation"] is True
        assert payload["missing_fields"] == ["origin", "destination", "departure_date"]
        assert payload["next_question_fields"] == ["origin"]
        assert payload["local_model"]["status"] == "OK"
        assert payload["degraded"] is False
        fields = {item["field"]: item for item in payload["normalized_fields"]}
        assert fields["seat_type"]["value"] == "SECOND_CLASS"
        assert fields["requested_attributes"]["value"] == ["PRICE"]
        assert fields["seat_type"]["raw_text"] == "二等座"
        assert fields["seat_type"]["source"] == "USER_EXPLICIT"
        assert fields["seat_type"]["target"]["kind"] == "PLAN"

        items = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [
            ("user", "二等座多少钱"),
            ("assistant", "请确认出发地"),
        ]


def test_missing_local_model_is_marked_in_unified_entry_without_extra_call(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["正常回答"])
    with _app_with_semantic(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(
            client, conversation_id, "明天从武汉到上海的高铁票有哪些"
        )
        run_id = posted["run_id"]
        events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
        assert terminal_types(events) == ["run.completed"]
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        payload = _semantic_payload(system)
        assert payload["local_model"]["status"] == "MISSING"
        assert payload["local_model"]["reason"] == "MODEL_NOT_FOUND"
        assert payload["degraded"] is True
        assert "LOCAL_MODEL_MISSING" in payload["degraded_reasons"]
        assert payload["assistant"]["status"] == "NOT_NEEDED"
        assert payload["business_intents"] == ["SEARCH_TRAIN"]
        assert "C:" not in system
        assert "D:" not in system
        assert "Traceback" not in system


def test_semantic_parse_exception_degrades_and_keeps_normal_answer(
    settings: Settings,
) -> None:
    class ExplodingSemanticService:
        async def parse(self, text: str, **_: Any) -> Any:
            raise RuntimeError("secret C:\\private\\service.py")

    model = ControlledModel(chunks=["仍然正常回答"])
    with _app_with_semantic(settings, model, ExplodingSemanticService()) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "触发解析异常")
        run_id = posted["run_id"]
        events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert terminal_types(events) == ["run.completed"]
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        payload = _semantic_payload(system)
        assert payload["status"] == "UNAVAILABLE"
        assert payload["degraded"] is True
        assert payload["reason"] == "SEMANTIC_PARSE_FAILED"
        assert "secret" not in system
        assert "private" not in system
        assert ".py" not in system


def test_cancel_during_semantic_parse_still_terminates_cancelled_once(
    settings: Settings,
) -> None:
    class SlowSemanticService:
        def __init__(self) -> None:
            self.started = threading.Event()

        async def parse(self, text: str, **_: Any) -> Any:
            self.started.set()
            await asyncio.sleep(30)

    slow = SlowSemanticService()
    model = ControlledModel(chunks=["不应调用"])
    with _app_with_semantic(settings, model, slow) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "慢解析取消")
        run_id = posted["run_id"]
        assert slow.started.wait(timeout=3)
        response = client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200
        assert response.json() == {"id": run_id, "status": "CANCELLED"}
        events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "task.cancelled",
            "run.cancelled",
        ]
        assert terminal_types(events) == ["run.cancelled"]
        assert len(model.calls) == 0
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "CANCELLED"
        items = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [
            ("user", "慢解析取消")
        ]


def test_unified_entry_uses_local_mock_openai_for_assisted_semantics(
    settings: Settings,
) -> None:
    server = _AssistMockServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        text = "帮我看看去上海，汉口出发"
        start = text.index("汉口")
        server.response_text = json.dumps({
            "intents": ["SEARCH_TRAIN"],
            "fields": [
                {
                    "field": "origin",
                    "raw_text": "汉口",
                    "start": start,
                    "end": start + 2,
                    "value": "汉口",
                }
            ],
        }, ensure_ascii=False)
        assist_settings = Settings(
            _env_file=None,
            database_url=settings.database_url,
            frontend_dist=settings.frontend_dist,
            nlp_model_dir=settings.nlp_model_dir,
            knowledge_index_dir=settings.knowledge_index_dir,
            speech_model_dir=settings.speech_model_dir,
            deepseek_api_key=SECRET,
            deepseek_model="deepseek-flash",
            deepseek_base_url=server.base_url,
            deepseek_timeout_seconds=5.0,
        )
        service = SemanticService(
            local_predictor=_low_confidence_predictor(),
            assist_parser=DeepSeekSemanticAssist(assist_settings),
        )
        model = ControlledModel(chunks=["已收到语义辅助"])
        with _app_with_semantic(settings, model, service) as (_app, client):
            conversation_id = create_conversation(client)
            posted = post_message(client, conversation_id, text)
            run_id = posted["run_id"]
            events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
            assert terminal_types(events) == ["run.completed"]
            assert len(server.requests) == 1
            assist_request = server.requests[0]
            assert assist_request["model"] == "deepseek-flash"
            assert [item["role"] for item in assist_request["messages"]] == [
                "system",
                "user",
            ]
            assert text in assist_request["messages"][1]["content"]
            assert len(model.calls) == 1
            system = model.calls[0][0].content
            payload = _semantic_payload(system)
            assert payload["assistant"]["status"] == "APPLIED"
            assert payload["assistant"]["applied_fields"] == ["origin"]
            fields = {item["field"]: item for item in payload["normalized_fields"]}
            assert fields["origin"]["value"]["station_code"] == "HKN"
            assert fields["origin"]["proposed_by"] == "ASSIST"
            assert SECRET not in system
            assert SECRET not in client.get(
                f"/api/conversations/{conversation_id}/messages"
            ).text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
