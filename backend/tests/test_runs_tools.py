from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

from fastapi.testclient import TestClient
from rag_retrieval_support import HashingEncoder, WeightedReranker
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)
from test_business_semantics import FakeLocalPredictor

from app.agent.execution_store import list_tool_executions
from app.agent.task_graph import TaskDefinition, TaskGraph
from app.agent.tool_registry import AgentContext, ToolRegistry, create_tool_registry
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.rag.build_index import build_knowledge_index
from app.rag.importer import import_knowledge
from app.rag.schema import DEFAULT_SOURCE_DIR
from app.rag.tool_schemas import GetKnowledgeSourceInput
from app.rag.tools import KnowledgeToolService
from app.railway.seed import seed_simulated_railway

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
ANSWER_TASK = {
    "task_id": "answer_generation",
    "tool": "deepseek_chat",
    "display_text": "生成回复",
}


@contextmanager
def _app_with_tools(
    settings: Settings,
    model: ControlledModel,
    *,
    registry_factory: Any = None,
    planner: Any = None,
    max_read_concurrency: int = 4,
) -> Iterator[tuple[Database, ToolRegistry, Any, TestClient]]:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    registry = (
        registry_factory(database)
        if registry_factory is not None
        else create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
    )
    semantic_service = SemanticService(local_predictor=FakeLocalPredictor())
    app = create_app(
        settings,
        database=database,
        chat_model=model,
        semantic_service=semantic_service,
        tool_registry=registry,
        tool_planner=planner,
        max_read_concurrency=max_read_concurrency,
    )
    with TestClient(app) as client:
        yield database, registry, app, client


def _semantic_payload(system_content: str) -> dict[str, Any]:
    marker = "【本轮业务语义解析"
    assert marker in system_content
    rest = system_content[system_content.index(marker):]
    return dict(json.loads(rest.split("\n", 1)[1].strip()))


def _tool_context_payload(system_content: str) -> dict[str, Any]:
    marker = "【本轮受控工具执行结果"
    assert marker in system_content
    rest = system_content[system_content.index(marker):]
    # 截取到语义段之前，确保工具上下文位于语义标记之前。
    assert "【本轮业务语义解析" in rest
    json_text = rest.split("【本轮业务语义解析", 1)[0].split("\n", 1)[1].strip()
    return dict(json.loads(json_text))


def test_single_search_tool_via_messages_entry_progress_answer_and_trace(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["已为您", "查询到车次"])
    with _app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "查询武汉到上海车次")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        assert events[0]["type"] == "run.started"
        assert events[1]["type"] == "task.started"
        assert events[1]["payload"] == ANSWER_TASK

        tool_started = [
            event["payload"]
            for event in events
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_started) == 1
        assert tool_started[0]["task_id"]
        assert tool_started[0]["display_text"] == "查询车次"
        assert tool_started[0]["depends_on"] == []
        tool_completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(tool_completed) == 1
        assert tool_completed[0]["task_id"] == tool_started[0]["task_id"]
        assert isinstance(tool_completed[0]["duration_ms"], (int, float))
        assert tool_completed[0]["duration_ms"] >= 0

        assert len(model.calls) == 1
        sent = model.calls[0]
        assert [item.role for item in sent] == ["system", "user"]
        system = sent[0].content
        assert sent[1].content == "查询武汉到上海车次"
        tool_payload = _tool_context_payload(system)
        assert tool_payload["tasks"][0]["tool"] == "search_trains"
        assert tool_payload["tasks"][0]["status"] == "COMPLETED"
        assert tool_payload["tasks"][0]["data"]["status"] == "SUCCESS"
        data = tool_payload["tasks"][0]["data"]["data"]
        assert data["departure_date"] == "2026-12-20"
        assert data["source"] == "LOCAL_SIMULATED"
        assert data["items"]
        assert "G2368" in system
        assert "37100" in system
        assert _semantic_payload(system)["business_intents"] == ["SEARCH_TRAIN"]
        assert "C:" not in system and "D:" not in system

        messages = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in messages] == [
            ("user", "查询武汉到上海车次"),
            ("assistant", "已为您查询到车次"),
        ]
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 1
        record = records[0]
        assert record.task_id == tool_started[0]["task_id"]
        assert record.tool_name == "search_trains"
        assert record.status == "COMPLETED"
        assert record.depends_on == []
        assert record.started_at is not None and record.finished_at is not None
        summary = record.redacted_summary
        assert summary is not None
        assert summary["status"] == "COMPLETED"
        assert summary["result_status"] == "SUCCESS"
        assert summary["item_count"] == len(data["items"])
        assert "武汉" not in json.dumps(summary, ensure_ascii=False)
        assert "departure_date" not in json.dumps(summary, ensure_ascii=False)

        # 删除会话级联清理执行轨迹。
        deleted = client.delete(f"/api/conversations/{conversation_id}")
        assert deleted.status_code == 204
        assert list_tool_executions(database, uuid.UUID(run_id)) == []


def test_compare_two_days_parallel_searches_and_single_terminal(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["两日票价对比如下"])
    barrier = threading.Barrier(2, timeout=3.0)
    original_handler: dict[str, Any] = {}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        spec = registry.spec("search_trains")
        assert spec is not None and spec.handler is not None
        original_handler["fn"] = spec.handler

        def concurrent_search(payload: Any, context: Any) -> Any:
            barrier.wait()
            return original_handler["fn"](payload, context)

        registry.override("search_trains", handler=concurrent_search)
        return registry

    with _app_with_tools(settings, model, registry_factory=registry_factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        started = [
            event["payload"]
            for event in events
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(started) == 2
        assert len(completed) == 2
        assert {item["task_id"] for item in started} == {
            item["task_id"] for item in completed
        }
        assert all(item["depends_on"] == [] for item in started)
        first_started_positions = [
            index
            for index, event in enumerate(events)
            if event["type"] == "task.started" and event["payload"]["tool"] == "search_trains"
        ]
        first_completed_position = next(
            index
            for index, event in enumerate(events)
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        )
        # 两个任务都在首个任务完成前开始，证明并发重叠。
        assert all(position < first_completed_position for position in first_started_positions)
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = _tool_context_payload(system)
        dates = sorted(
            item["data"]["data"]["departure_date"] for item in tool_payload["tasks"]
        )
        assert dates == ["2026-12-25", "2026-12-26"]
        assert all(item["status"] == "COMPLETED" for item in tool_payload["tasks"])
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 2
        assert {record.status for record in records} == {"COMPLETED"}
        assert all(record.depends_on == [] for record in records)


def test_compare_partial_failure_still_answers_with_success_and_degraded_info(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["周六可查，周五查询失败"])
    original: dict[str, Any] = {}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        spec = registry.spec("search_trains")
        assert spec is not None and spec.handler is not None
        original["fn"] = spec.handler

        def partial_search(payload: Any, context: Any) -> Any:
            if payload.departure_date.isoformat() == "2026-12-25":
                from app.railway.schemas import SearchTrainsOutput, ToolError

                return SearchTrainsOutput(
                    status="FAILED",
                    data=None,
                    error=ToolError(
                        code="QUERY_FAILED",
                        message="铁路查询处理失败，请稍后重试",
                        retryable=False,
                    ),
                    missing_fields=[],
                    degraded=False,
                )
            return original["fn"](payload, context)

        registry.override("search_trains", handler=partial_search)
        return registry

    with _app_with_tools(settings, model, registry_factory=registry_factory) as (
        database,
        _registry,
        _app,
        client,
    ):
        conversation_id = create_conversation(client)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                slots={"origin": "武汉", "destination": "上海"},
            )
        posted = post_message(client, conversation_id, "比较周五周六票价")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert terminal_types(events) == ["run.completed"]
        failed = [
            event["payload"]
            for event in events
            if event["type"] == "task.failed" and event["payload"]["tool"] == "search_trains"
        ]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(failed) == 1 and len(completed) == 1
        assert failed[0]["error"]["code"] == "QUERY_FAILED"
        assert len(model.calls) == 1
        system = model.calls[0][0].content
        tool_payload = _tool_context_payload(system)
        statuses = sorted(item["status"] for item in tool_payload["tasks"])
        assert statuses == ["COMPLETED", "FAILED"]
        failed_entry = next(
            item for item in tool_payload["tasks"] if item["status"] == "FAILED"
        )
        assert failed_entry["error"]["code"] == "QUERY_FAILED"
        completed_entry = next(
            item for item in tool_payload["tasks"] if item["status"] == "COMPLETED"
        )
        assert completed_entry["data"]["data"]["departure_date"] == "2026-12-26"
        records = list_tool_executions(database, uuid.UUID(run_id))
        assert len(records) == 2
        assert sorted(record.status for record in records) == ["COMPLETED", "FAILED"]


def test_two_turn_search_then_compare_reads_previous_focus_route(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["已查车次"], ["两日对比"]])
    with _app_with_tools(settings, model) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        first = post_message(client, conversation_id, "查询武汉到上海车次", client_message_id="m1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        second = post_message(client, conversation_id, "比较周五周六票价", client_message_id="m2")
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, second["run_id"])
        assert terminal_types(events) == ["run.completed"]
        completed = [
            event["payload"]
            for event in events
            if event["type"] == "task.completed" and event["payload"]["tool"] == "search_trains"
        ]
        assert len(completed) == 2
        system = model.calls[1][0].content
        tool_payload = _tool_context_payload(system)
        dates = sorted(
            item["data"]["data"]["departure_date"] for item in tool_payload["tasks"]
        )
        assert dates == ["2026-12-25", "2026-12-26"]
        records = list_tool_executions(database, uuid.UUID(second["run_id"]))
        assert len(records) == 2


def test_no_tool_clarification_and_unavailable_policy_keep_existing_event_sequence(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["请补充出发地"], ["无法提供未交付能力"]])
    with _app_with_tools(settings, model) as (database, registry, _app, client):
        conversation_id = create_conversation(client)
        clarification = post_message(
            client, conversation_id, "二等座多少钱", client_message_id="c1"
        )
        wait_for_run(client, clarification["run_id"])
        events = read_all_events(client, clarification["run_id"])
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert events[1]["payload"] == ANSWER_TASK
        assert events[3]["payload"] == ANSWER_TASK
        assert list_tool_executions(database, uuid.UUID(clarification["run_id"])) == []
        assert "【本轮受控工具执行结果" not in model.calls[0][0].content

        knowledge = registry.spec("search_railway_knowledge")
        assert knowledge is not None and knowledge.available is True
        assert knowledge.handler is not None

        policy = post_message(
            client, conversation_id, "退票规定是什么", client_message_id="c2"
        )
        run = wait_for_run(client, policy["run_id"])
        assert run["status"] == "COMPLETED"
        policy_events = read_all_events(client, policy["run_id"])
        assert terminal_types(policy_events) == ["run.completed"]
        failed = [
            event["payload"]
            for event in policy_events
            if event["type"] == "task.failed"
            and event["payload"]["tool"] == "search_railway_knowledge"
        ]
        assert len(failed) == 1
        assert failed[0]["error"]["code"] in {
            "KNOWLEDGE_INDEX_UNAVAILABLE",
            "KNOWLEDGE_BASE_UNAVAILABLE",
        }
        assert not any(
            event["type"] == "task.completed"
            and event["payload"]["tool"] == "search_railway_knowledge"
            for event in policy_events
        )
        assert len(model.calls) == 2
        policy_system = model.calls[1][0].content
        policy_payload = _tool_context_payload(policy_system)
        assert policy_payload["tasks"][0]["status"] == "FAILED"
        assert policy_payload["tasks"][0]["error"]["code"] == failed[0]["error"]["code"]
        assert "items" not in json.dumps(policy_payload, ensure_ascii=False)
        records = list_tool_executions(database, uuid.UUID(policy["run_id"]))
        assert len(records) == 1
        assert records[0].status == "FAILED"
        assert records[0].tool_name == "search_railway_knowledge"


def test_compare_and_policy_dispatches_knowledge_failure_does_not_block_price_compare(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["两日票价已查，退票政策检索不可用"])
    with _app_with_tools(settings, model) as (database, _registry, _app, client):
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
        tool_payload = _tool_context_payload(system)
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

    with _app_with_tools(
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
        tool_payload = _tool_context_payload(system)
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

    with _app_with_tools(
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
            event for event in events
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


class _StaticPlanner:
    def __init__(self, tasks: list[TaskDefinition]) -> None:
        self._tasks = tasks

    def plan(self, parse_result: Any, binding: Any, registry: Any, context: Any) -> Any:
        from app.agent.tool_planner import PlannedExecution

        return PlannedExecution(graph=TaskGraph(tasks=list(self._tasks)))


def test_rejected_plan_does_not_dispatch_or_fake_tool_success(
    settings: Settings,
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(chunks=["已按受控结果说明"])
    calls = {"count": 0}

    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )
        registry.override(
            "resolve_station",
            handler=lambda payload, context: calls.__setitem__("count", calls["count"] + 1),
        )
        return registry

    planner = _StaticPlanner(
        [
            TaskDefinition(
                task_id="bad",
                tool="prepare_booking",
                params={
                    "trip_id": str(uuid.uuid4()),
                    "revision": 1,
                    "option_id": str(uuid.uuid4()),
                    "passenger_ids": [str(uuid.uuid4())],
                },
            )
        ]
    )
    with _app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "帮我购票")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert terminal_types(events) == ["run.completed"]
        assert calls["count"] == 0
        assert list_tool_executions(database, uuid.UUID(run_id)) == []
        system = model.calls[0][0].content
        assert "TOOL_NOT_AVAILABLE" in system or "TOOL_PLAN_REJECTED" in system
        assert "C:" not in system and "D:" not in system
        assert _semantic_payload(system)["authorized"] is False
