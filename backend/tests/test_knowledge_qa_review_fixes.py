from __future__ import annotations

import threading
from typing import Any

from run_support import (
    ControlledModel,
    capture_railmind_logs,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from test_knowledge_qa_api import _app_with_qa

from app.agent.errors import ErrorInfo
from app.conversation.context_builder import (
    ContextRequest,
    KnowledgeEvidence,
    build_context,
)
from app.core.config import Settings


def _chat_messages(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _chat_state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _branches(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/branches")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


class _StopReranker:
    def score(self, query: str, passages: list[str]) -> list[float]:
        scores: list[float] = []
        for passage in passages:
            score = 0.0
            if "停运" in query:
                if "因列车停运导致旅客退票" in passage:
                    score += 24.0
                if "不办理退票" in passage:
                    score -= 4.0
            scores.append(score)
        return scores


def test_knowledge_ask_use_case_logs_redacted_search_and_model_failures(
    settings: Settings, tmp_path: Any
) -> None:
    secret = "C:\\private\\secret-token-123"
    model = ControlledModel(answers=[["不应展示的模型回答"]])
    with _app_with_qa(settings, model) as (_database, registry, client):
        def broken_search(_payload: Any, _context: Any) -> Any:
            raise RuntimeError(secret)

        registry.override("search_railway_knowledge", handler=broken_search)
        with capture_railmind_logs() as logs:
            failed = client.post(
                "/api/knowledge/ask",
                json={"question": "开车前48小时以上退票费怎么收？"},
            )
        assert failed.status_code == 200, failed.text
        body = failed.json()
        assert body["status"] == "FAILED"
        assert body["citations"] == []
        assert "12306" in body["answer"]
        assert secret not in failed.text
        joined = "\n".join(logs)
        assert "KNOWLEDGE_SEARCH_FAILED" in joined
        assert "RuntimeError" in joined
        assert secret not in joined and "Traceback" not in joined

    failing_model = ControlledModel(
        answers=[["片段"]], exception_after=RuntimeError(secret)
    )
    failing_settings = settings.model_copy(
        update={
            "database_url": f"sqlite:///{(tmp_path / 'model-fail.db').as_posix()}",
            "knowledge_index_dir": tmp_path / "model-fail-index",
        }
    )
    with _app_with_qa(failing_settings, failing_model) as (
        _database,
        _registry,
        client,
    ):
        with capture_railmind_logs() as logs:
            response = client.post(
                "/api/knowledge/ask",
                json={"question": "开车前48小时以上退票费怎么收？"},
            )
        assert response.status_code == 503, response.text
        error = response.json()["error"]
        assert error["code"] == "SERVICE_UNAVAILABLE"
        assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
        assert secret not in response.text
        joined = "\n".join(logs)
        assert "DEEPSEEK_UNAVAILABLE" in joined
        assert secret not in joined and "Traceback" not in joined


def test_chat_student_purchase_question_enters_strict_validation_and_blocks(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[
            ["符合条件的学生每学年可购买99次学生优惠票 [E1]"],
            ["学生优惠票需要满足条件 [E9]"],
        ]
    )
    with _app_with_qa(settings, model) as (_database, _registry, client):
        conversation_id = create_conversation(client, "学生购票条件严格校验")
        first = post_message(
            client,
            conversation_id,
            "购买学生优惠票需要哪些条件？",
            client_message_id="buy-1",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        second = post_message(
            client,
            conversation_id,
            "购买学生优惠票需要哪些条件？",
            client_message_id="buy-2",
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        items = _chat_messages(client, conversation_id)
        assistants = [item for item in items if item["role"] == "assistant"]
        assert len(assistants) == 2
        assert all(item["citations"] == [] for item in assistants)
        assert "99次" not in assistants[0]["content"]
        assert "E9" not in assistants[1]["content"]
        assert "12306" in assistants[0]["content"]
        assert "12306" in assistants[1]["content"]
        snapshot = _chat_state(client, conversation_id)["focus"]["last_knowledge_qa"]
        assert snapshot["status"] == "BLOCKED"
        assert snapshot["reason_code"] == "INVALID_CITATION"
        events = read_all_events(client, second["run_id"])
        assert any(event["type"] == "message.delta" for event in events)
        assert not any(
            event["type"] == "message.delta"
            and "E9" in str(event["payload"].get("text", ""))
            for event in events
        )


def test_chat_knowledge_cancel_and_failure_never_persist_unvalidated_answer(
    settings: Settings,
) -> None:
    gate = threading.Event()
    model = ControlledModel(answers=[["退票费按票价99%计 [E1]"]], gate=gate)
    with _app_with_qa(settings, model) as (_database, _registry, client):
        conversation_id = create_conversation(client, "知识取消")
        posted = post_message(
            client,
            conversation_id,
            "开车前48小时以上退票费怎么收？",
            client_message_id="cancel-1",
        )
        assert model.first_sent.wait(timeout=3)
        cancelled = client.post(f"/api/runs/{posted['run_id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "CANCELLED"
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "CANCELLED"
        messages = _chat_messages(client, conversation_id)
        assert [item["role"] for item in messages] == ["user"]
        events = read_all_events(client, posted["run_id"])
        assert not any(
            event["type"] == "message.delta" and "99%" in str(event["payload"])
            for event in events
        )
        branch = _branches(client, conversation_id)
        assert branch[0]["run_status"] == "CANCELLED"
        assert branch[0]["assistant_message_id"] is None
        assert branch[0]["answer"] == ""
        gate.set()

    failing = ControlledModel(
        answers=[["退票费按票价99%计 [E1]"]],
        error_after=ErrorInfo(
            code="DEEPSEEK_TIMEOUT",
            message="模型响应超时，请稍后重试",
            retryable=True,
        ),
    )
    with _app_with_qa(settings, failing) as (_database, _registry, client):
        conversation_id = create_conversation(client, "知识失败")
        posted = post_message(
            client,
            conversation_id,
            "开车前48小时以上退票费怎么收？",
            client_message_id="fail-1",
        )
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "FAILED"
        assert run["error_code"] == "DEEPSEEK_TIMEOUT"
        messages = _chat_messages(client, conversation_id)
        assert [item["role"] for item in messages] == ["user"]
        events = read_all_events(client, posted["run_id"])
        assert not any(
            event["type"] == "message.delta" and "99%" in str(event["payload"])
            for event in events
        )
        branch = _branches(client, conversation_id)
        assert branch[0]["run_status"] == "FAILED"
        assert branch[0]["error_code"] == "DEEPSEEK_TIMEOUT"
        assert branch[0]["assistant_message_id"] is None
        assert branch[0]["answer"] == ""


def test_after_departure_negated_abnormal_keeps_clarifying_and_true_stop_cites_rule(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[["因列车停运导致旅客退票，不收退票费 [E1]"]]
    )
    with _app_with_qa(settings, model, reranker=_StopReranker()) as (
        _database,
        _registry,
        client,
    ):
        ambiguous = client.post(
            "/api/knowledge/ask", json={"question": "列车已经开了还能退票吗？"}
        ).json()
        assert ambiguous["status"] in {"CONFLICT", "NEEDS_CLARIFICATION"}
        history = [
            {"role": "user", "content": "列车已经开了还能退票吗？"},
            {"role": "assistant", "content": ambiguous["answer"]},
        ]
        still_unknown = client.post(
            "/api/knowledge/ask",
            json={"question": "不是晚点", "history": history},
        ).json()
        assert still_unknown["status"] in {"CONFLICT", "NEEDS_CLARIFICATION"}
        assert "conditions.refund_reason" in still_unknown["missing_fields"]
        assert still_unknown["citations"] == []
        assert still_unknown["resolution"]["is_followup"] is True
        assert "refund_reason" not in still_unknown["resolution"]["conditions"]
        assert len(model.calls) == 0

        stopped = client.post(
            "/api/knowledge/ask",
            json={"question": "不是晚点，是停运", "history": history},
        ).json()
        assert stopped["status"] == "ANSWERED", stopped
        assert stopped["resolution"]["conditions"]["refund_reason"] == "列车停运"
        assert stopped["resolution"]["is_followup"] is True
        assert stopped["citations"]
        assert "停运" in stopped["citations"][0]["excerpt"]
        assert len(model.calls) == 1
        assert "列车停运" in model.calls[0][0].content


def test_context_bundle_exposes_structured_knowledge_items_for_validation() -> None:
    items = [
        KnowledgeEvidence(
            chunk_id="c-1",
            version="2026-12-20",
            content="开车前48小时以上退票按票价5%计。",
            relevance=0.9,
            related_intents=["QUERY_POLICY"],
            evidence_id="E1",
        ),
        KnowledgeEvidence(
            chunk_id="c-2",
            version="2026-12-20",
            content="学生优惠票每学年可购买四次单程票。",
            relevance=0.8,
            related_intents=["QUERY_POLICY"],
            evidence_id="E2",
        ),
    ]
    bundle = build_context(
        ContextRequest(
            input_text="退票费怎么收？",
            intents=["QUERY_POLICY"],
            knowledge_items=items,
            max_knowledge_items=7,
        )
    )
    selected = getattr(bundle, "knowledge_items", None)
    assert selected is not None
    assert [item.evidence_id for item in selected] == ["E1", "E2"]
