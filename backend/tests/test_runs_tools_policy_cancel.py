from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from rag_retrieval_support import HashingEncoder, WeightedReranker
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)
from tools_api_support import (
    FIXED_NOW,
    app_with_tools,
    tool_context_payload,
)

from app.agent.execution_store import list_tool_executions
from app.agent.tool_registry import AgentContext, ToolRegistry, create_tool_registry
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.session import Database
from app.rag.build_index import build_knowledge_index
from app.rag.importer import import_knowledge
from app.rag.schema import DEFAULT_SOURCE_DIR
from app.rag.tool_schemas import GetKnowledgeSourceInput
from app.rag.tools import KnowledgeToolService


def test_compare_and_policy_dispatches_knowledge_failure_does_not_block_price_compare(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["两日票价已查，退票政策检索不可用"])
    with app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价，顺便查退票规定")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        completed_tools = [
            event["payload"]["tool"]
            for event in events
            if event["type"] == "task.completed"
        ]
        assert completed_tools.count("search_trains") == 2
        failed = [
            event["payload"]
            for event in events
            if event["type"] == "task.failed"
        ]
        assert len(failed) == 1
        assert failed[0]["tool"] == "search_railway_knowledge"
        assert failed[0]["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = tool_context_payload(system)
        assert sorted(item["tool"] for item in tool_payload["tasks"]) == [
            "search_railway_knowledge",
            "search_trains",
            "search_trains",
        ]
        knowledge_entry = next(
            item
            for item in tool_payload["tasks"]
            if item["tool"] == "search_railway_knowledge"
        )
        assert knowledge_entry["status"] == "FAILED"
        assert knowledge_entry["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
        assert knowledge_entry.get("data") is None
        search_entries = [
            item for item in tool_payload["tasks"] if item["tool"] == "search_trains"
        ]
        assert sorted(
            item["data"]["data"]["departure_date"] for item in search_entries
        ) == ["2026-12-25", "2026-12-26"]
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert sorted(record.status for record in records) == [
            "COMPLETED",
            "COMPLETED",
            "FAILED",
        ]


def test_policy_tool_dispatches_real_retrieval_evidence_when_index_ready(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["退票规定见证据"])
    encoder = HashingEncoder()
    reranker = WeightedReranker([("退票", 5.0)])
    knowledge_holder: dict[str, Any] = {}

    def registry_factory(database: Database) -> ToolRegistry:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok
        build_knowledge_index(database, settings.knowledge_index_dir, encoder)
        knowledge = KnowledgeToolService(
            database,
            index_dir=settings.knowledge_index_dir,
            encoder=encoder,
            reranker=reranker,
            clock=lambda: FIXED_NOW,
        )
        knowledge_holder["service"] = knowledge
        return create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=settings,
            knowledge_service=knowledge,
        )

    with app_with_tools(
        settings, model, registry_factory=registry_factory
    ) as (database, registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "退票规定是什么")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed"
            and event["payload"]["tool"] == "search_railway_knowledge"
        ]
        assert len(completed) == 1
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = tool_context_payload(system)
        entry = tool_payload["tasks"][0]
        assert entry["tool"] == "search_railway_knowledge"
        assert entry["status"] == "COMPLETED"
        output = entry["data"]
        assert output["status"] in {"SUCCESS", "NEEDS_INPUT", "NO_RESULT"}
        assert output["data"]["items"]
        first = output["data"]["items"][0]
        assert first["version"]
        assert first["source_url"].startswith("https://")
        assert first["content"]
        assert first["chunk_id"]
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 1
        assert records[0].tool_name == "search_railway_knowledge"
        assert records[0].status == "COMPLETED"

        source_spec = registry.spec("get_knowledge_source")
        assert source_spec is not None and source_spec.handler is not None

        source = source_spec.handler(
            GetKnowledgeSourceInput(
                chunk_id=uuid.UUID(first["chunk_id"]),
                version=first["version"],
            ),
            AgentContext(
                run_id=uuid.uuid4(), conversation_id=uuid.UUID(conversation_id)
            ),
        )
        assert source.status.value == "SUCCESS"
        assert source.data is not None
        assert source.data.content
        assert source.data.source_url == first["source_url"]


def test_cancel_during_tool_does_not_dispatch_more_or_call_answer_model(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["不应调用回答模型"])
    release = threading.Event()
    handler_started = threading.Event()
    calls = {"count": 0}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )

        def slow_search(payload: Any, context: Any) -> Any:
            calls["count"] += 1
            handler_started.set()
            release.wait(timeout=5)
            return registry.spec("search_trains").handler(  # type: ignore[union-attr]
                payload, context
            )

        registry.override("search_trains", handler=slow_search)
        return registry

    with app_with_tools(
        settings,
        model,
        registry_factory=registry_factory,
        max_read_concurrency=1,
    ) as (database, _registry, app, client):
        app.state.run_manager.cancel_grace_seconds = 3.0
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价")
        run_id = posted["run_id"]
        assert handler_started.wait(timeout=3)
        response = client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200
        assert response.json() == {"id": run_id, "status": "CANCELLED"}
        events = read_all_events(client, run_id)
        types = [event["type"] for event in events]
        assert types[0:2] == ["run.started", "task.started"]
        assert "task.started" in types
        tool_starts = [
            event
            for event in events
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_starts) == 1
        assert not any(
            event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
            for event in events
        )
        assert len(terminal_types(events)) == 1
        assert terminal_types(events) == ["run.cancelled"]
        assert len(model.calls) == 0
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "CANCELLED"
        assert run["assistant_message_id"] is None
        messages = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [item["role"] for item in messages] == ["user"]

        records_before = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records_before) == 1
        assert records_before[0].status == "CANCELLED"
        assert calls["count"] == 1
        before_events = list(events)

        release.set()
        time.sleep(0.15)
        assert read_all_events(client, run_id) == before_events
        records_after = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records_after) == 1
        assert records_after[0].status == "CANCELLED"
        assert records_after[0].redacted_summary is not None
        assert records_after[0].redacted_summary["status"] == "CANCELLED"
        assert len(model.calls) == 0
        assert len(terminal_types(read_all_events(client, run_id))) == 1
