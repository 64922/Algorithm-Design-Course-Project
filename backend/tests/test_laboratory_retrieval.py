from __future__ import annotations

import json
import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    wait_for_run,
)
from test_knowledge_qa_api import _app_with_qa
from tools_api_support import FIXED_NOW, StaticPlanner, app_with_tools

from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.core.config import Settings
from app.rag.model_runtime import ModelRuntimeError


def _assert_snapshot_shape(analysis: dict[str, Any]) -> None:
    assert set(analysis) == {
        "status", "mode", "degraded", "degraded_reasons", "reranked",
        "original_query", "resolved_query", "conditions", "category",
        "index_generation", "embedding_model", "queried_at", "timings_ms",
        "sufficiency", "trace", "evidence", "error", "run_id",
    }
    assert analysis["mode"] in {
        "REAL", "DEGRADED", "DEGRADED_RRF_FALLBACK", "NO_EVIDENCE",
        "NEEDS_CLARIFICATION", "UNAVAILABLE", "FAILED",
    }
    assert isinstance(analysis["degraded_reasons"], list)
    if analysis["trace"] is not None:
        trace = analysis["trace"]
        assert len(trace["bm25"]) <= 10
        assert len(trace["vector"]) <= 10
        assert len(trace["rrf"]) <= 10
        assert isinstance(trace["reranked"], bool)
        assert isinstance(trace["final_chunk_ids"], list)
        if trace["rerank"] is not None:
            assert len(trace["rerank"]) <= 6
    for item in analysis["evidence"]:
        assert 0 <= len(item["excerpt"]) <= 300
        assert item["rank"] >= 1
        assert item["rank_source"] in {"RERANK", "RRF_FALLBACK", "RELATED_EXPANSION"}
        assert isinstance(item["elapsed_ms"], float)


def test_same_turn_chat_retrieval_persists_and_reads_real_analysis(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["开车前48小时以上退票的，按票价5%计 [E1]"]])
    with _app_with_qa(settings, model) as (database, _registry, client):
        conversation_id = create_conversation(client, "检索分析")
        question = "开车前48小时以上退票费怎么收？"
        posted = post_message(client, conversation_id, question, client_message_id="q1")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        response = client.get(
            f"/api/lab/conversations/{conversation_id}/retrieval"
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["conversation_id"] == conversation_id
        assert body["available"] is True
        assert body["reason"] is None
        assert body["run_id"] == posted["run_id"]
        analysis = body["analysis"]
        _assert_snapshot_shape(analysis)
        assert analysis["run_id"] == posted["run_id"]
        assert analysis["status"] == "SUCCESS"
        assert analysis["mode"] == "REAL"
        assert analysis["degraded"] is False
        assert analysis["degraded_reasons"] == []
        assert analysis["reranked"] is True
        assert analysis["original_query"] == question
        assert analysis["resolved_query"].strip()
        assert analysis["category"] is None
        assert analysis["conditions"] == {"policy_topic": "REFUND"}
        timings = analysis["timings_ms"]
        assert set(timings) == {
            "lexical_ms", "vector_ms", "fusion_ms", "rerank_ms",
            "expansion_ms", "total_ms",
        }
        assert all(isinstance(value, (int, float)) and value >= 0 for value in timings.values())
        assert analysis["sufficiency"]["level"] == "SUFFICIENT"
        trace = analysis["trace"]
        assert trace["reranked"] is True
        assert trace["rerank"] is not None
        assert trace["bm25"] and trace["vector"] and trace["rrf"]
        assert trace["final_chunk_ids"]
        assert [item["chunk_id"] for item in analysis["evidence"]] == trace["final_chunk_ids"]
        assert analysis["evidence"][0]["title"] == "售票窗口退票"
        assert analysis["evidence"][0]["rank_source"] == "RERANK"
        assert 0 <= len(analysis["evidence"][0]["excerpt"]) <= 300
        assert analysis["error"] is None
        state = client.get(f"/api/conversations/{conversation_id}").json()["state"]
        stored = state["focus"]["retrieval_analyses"]
        assert posted["run_id"] in stored
        assert stored[posted["run_id"]]["resolved_query"] == analysis["resolved_query"]
        raw = json.dumps(body, ensure_ascii=False)
        assert "售票窗口退票" in raw
        assert "content" not in raw
        assert str(database.engine.url) not in raw

        run_scoped = client.get(
            f"/api/lab/conversations/{conversation_id}/retrieval",
            params={"run_id": posted["run_id"]},
        )
        assert run_scoped.status_code == 200
        assert run_scoped.json()["run_id"] == posted["run_id"]

        other = create_conversation(client, "无检索")
        plain = post_message(client, other, "你好", client_message_id="q2")
        assert wait_for_run(client, plain["run_id"])["status"] == "COMPLETED"
        empty = client.get(f"/api/lab/conversations/{other}/retrieval")
        assert empty.status_code == 200
        assert empty.json() == {
            "conversation_id": other,
            "run_id": None,
            "available": False,
            "reason": "NO_RETRIEVAL",
            "analysis": None,
        }
        missing_run = client.get(
            f"/api/lab/conversations/{other}/retrieval",
            params={"run_id": plain["run_id"]},
        )
        assert missing_run.status_code == 200
        assert missing_run.json()["available"] is False
        assert missing_run.json()["run_id"] == plain["run_id"]
        wrong = client.get(
            f"/api/lab/conversations/{other}/retrieval",
            params={"run_id": posted["run_id"]},
        )
        assert wrong.status_code == 404
        unknown = client.get(f"/api/lab/conversations/{uuid.uuid4()}/retrieval")
        assert unknown.status_code == 404


def test_retrieval_search_diagnostic_covers_real_no_evidence_degraded_and_unavailable(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["不会用于诊断端点"]])
    with _app_with_qa(settings, model) as (database, _registry, client):
        before_state = client.get("/api/conversations").json()
        response = client.get(
            "/api/lab/retrieval/search",
            params={"q": "开车前48小时以上退票费怎么收？"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["query"] == "开车前48小时以上退票费怎么收？"
        analysis = body["analysis"]
        _assert_snapshot_shape(analysis)
        assert analysis["mode"] == "REAL"
        assert analysis["run_id"] is None
        assert analysis["evidence"]
        assert analysis["degraded"] is False
        assert client.get("/api/conversations").json() == before_state

        none = client.get(
            "/api/lab/retrieval/search",
            params={"q": "量子纠缠火星旅行是什么？"},
        )
        assert none.status_code == 200, none.text
        none_analysis = none.json()["analysis"]
        _assert_snapshot_shape(none_analysis)
        assert none_analysis["status"] == "NO_RESULT"
        assert none_analysis["mode"] == "NO_EVIDENCE"
        assert none_analysis["evidence"] == []
        assert none_analysis["sufficiency"]["level"] == "NONE"
        assert none_analysis["trace"] is not None
        assert none_analysis["trace"]["final_chunk_ids"] == []

        clarify = client.get(
            "/api/lab/retrieval/search",
            params={"q": "列车已经开了还能退票吗"},
        )
        assert clarify.status_code == 200, clarify.text
        clarify_analysis = clarify.json()["analysis"]
        assert clarify_analysis["status"] == "NEEDS_INPUT"
        assert clarify_analysis["mode"] == "NEEDS_CLARIFICATION"
        assert clarify_analysis["sufficiency"]["requires_clarification"] is True
        assert "conditions.refund_reason" in clarify_analysis["sufficiency"]["missing_fields"]
        assert clarify_analysis["evidence"]

        blank = client.get("/api/lab/retrieval/search", params={"q": "   "})
        assert blank.status_code == 422
        too_long = client.get("/api/lab/retrieval/search", params={"q": "问" * 2001})
        assert too_long.status_code == 422


def test_retrieval_analysis_marks_degraded_rrf_fallback_and_unavailable(
    settings: Settings,
) -> None:
    class _FailingReranker:
        def score(self, query: str, passages: list[str]) -> list[float]:
            raise ModelRuntimeError("MODEL_INFERENCE_FAILED")

    model = ControlledModel(answers=[["不会用于诊断端点"]])
    with _app_with_qa(settings, model, reranker=_FailingReranker()) as (
        _database, _registry, client
    ):
        response = client.get(
            "/api/lab/retrieval/search",
            params={"q": "开车前48小时以上退票费怎么收？"},
        )
        assert response.status_code == 200, response.text
        analysis = response.json()["analysis"]
        _assert_snapshot_shape(analysis)
        assert analysis["mode"] == "DEGRADED_RRF_FALLBACK"
        assert analysis["degraded"] is True
        assert analysis["degraded_reasons"]
        assert analysis["reranked"] is False
        assert analysis["trace"]["rerank"] is None
        assert analysis["trace"]["reranked"] is False
        assert analysis["evidence"]
        assert all(item["rank_source"] == "RRF_FALLBACK" for item in analysis["evidence"])

    with _app_with_qa(settings, model) as (_database, _registry, client):
        import shutil

        shutil.rmtree(settings.knowledge_index_dir)
        response = client.get(
            "/api/lab/retrieval/search",
            params={"q": "退票费怎么收"},
        )
        assert response.status_code == 200, response.text
        analysis = response.json()["analysis"]
        _assert_snapshot_shape(analysis)
        assert analysis["status"] == "UNAVAILABLE"
        assert analysis["mode"] == "UNAVAILABLE"
        assert analysis["evidence"] == []
        assert analysis["trace"] is None
        assert analysis["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"


def test_failed_run_does_not_persist_retrieval_snapshot(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=[], exception_after=RuntimeError("boom"))
    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="search_railway_knowledge",
                tool="search_railway_knowledge",
                params={
                    "original_query": "退票规定是什么",
                    "resolved_query": "退票规定是什么",
                },
            )
        ]
    )

    def registry_factory(database: Any) -> ToolRegistry:
        return create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)

    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "退票规定是什么")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "FAILED"
        response = client.get(
            f"/api/lab/conversations/{conversation_id}/retrieval",
            params={"run_id": posted["run_id"]},
        )
        assert response.status_code == 200, response.text
        assert response.json()["available"] is False
        assert response.json()["reason"] == "NO_RETRIEVAL"
        assert response.json()["analysis"] is None


def test_chat_knowledge_unavailable_is_recorded_as_diagnosable_snapshot(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["知识索引不可用"]])
    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="search_railway_knowledge",
                tool="search_railway_knowledge",
                params={
                    "original_query": "退票规定是什么",
                    "resolved_query": "退票规定是什么",
                },
            )
        ]
    )

    def registry_factory(database: Any) -> ToolRegistry:
        return create_tool_registry(database, clock=lambda: FIXED_NOW, settings=settings)

    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "退票规定是什么")
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        response = client.get(f"/api/lab/conversations/{conversation_id}/retrieval")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["available"] is True
        analysis = body["analysis"]
        _assert_snapshot_shape(analysis)
        assert analysis["status"] == "UNAVAILABLE"
        assert analysis["mode"] == "UNAVAILABLE"
        assert analysis["original_query"] == "退票规定是什么"
        assert analysis["resolved_query"] == "退票规定是什么"
        assert analysis["evidence"] == []
        assert analysis["error"]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"
