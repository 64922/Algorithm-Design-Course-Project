from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from app.conversation.context_builder import (
    MAX_CONTEXT_TOKENS,
    MAX_RECENT_TURNS,
    ContextMessage,
    ContextRequest,
    KnowledgeEvidence,
    TripContext,
    build_context,
    estimate_tokens,
    render_context_sections,
)
from app.conversation.display_refs import DisplayItem, create_display_collection
from app.conversation.state_tracker import (
    PendingOperation,
    ReferenceBinding,
    SessionMemory,
    TrackedSlot,
    WorkingMemory,
)

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def _messages(turns: int) -> list[ContextMessage]:
    items: list[ContextMessage] = []
    for index in range(turns):
        items.append(ContextMessage(role="user", content=f"用户第{index + 1}轮问题"))
        items.append(ContextMessage(role="assistant", content=f"助手第{index + 1}轮回答"))
    return items


def _display_collection(stale: bool = False):
    return create_display_collection(
        "result-1",
        [
            DisplayItem(
                position=1,
                stable_id="C1",
                kind="CANDIDATE",
                fields={"train_number": "G1001", "arrival_at": "09:00"},
            ),
            DisplayItem(
                position=2,
                stable_id="C2",
                kind="CANDIDATE",
                fields={"train_number": "G1003", "arrival_at": "10:30"},
            ),
        ],
        display_version=2,
        queried_at=NOW - timedelta(minutes=5),
        expires_at=NOW - timedelta(minutes=1) if stale else NOW + timedelta(minutes=30),
        stale=stale,
    )


def _working() -> WorkingMemory:
    return WorkingMemory(
        turn=3,
        active_focus={"kind": "PLAN", "reference": "plan-1"},
        slots={
            "PLAN": {
                "origin": TrackedSlot(
                    field="origin", value="武汉", source="USER_EXPLICIT",
                    priority=50, turn=3, target="PLAN",
                ),
                "constraint": TrackedSlot(
                    field="constraint", value="最晚12点到", source="USER_EXPLICIT",
                    priority=50, turn=3, target="PLAN",
                ),
            }
        },
        missing_fields=["return_date"],
        next_question_fields=["return_date"],
        pending_operation=PendingOperation(
            operation_id="op-keep-1",
            operation_type="BOOK_TICKET",
            status="PENDING",
            targets=[{"passenger": "本人"}],
            quote={"amount_fen": 12300},
            expires_at=(NOW + timedelta(minutes=5)).isoformat(),
        ),
        reference_bindings=[
            ReferenceBinding(
                field="options_reference",
                object_key="PLAN",
                collection_id="result-1",
                display_version=2,
                position=2,
                stable_id="C2",
                kind="CANDIDATE",
                stale=True,
                requires_revalidation=True,
                revalidation_tool="check_availability",
                turn=3,
            )
        ],
        revalidation_required=[
            ReferenceBinding(
                field="options_reference",
                object_key="PLAN",
                collection_id="result-1",
                display_version=2,
                position=2,
                stable_id="C2",
                kind="CANDIDATE",
                stale=True,
                requires_revalidation=True,
                revalidation_tool="check_availability",
                turn=3,
            )
        ],
    )


def test_context_builds_six_sources_within_13000_token_budget() -> None:
    request = ContextRequest(
        input_text="第二趟几点到，顺便问退票规定",
        messages=_messages(2),
        working_memory=_working(),
        session_memory=SessionMemory(
            display_collections=[_display_collection(stale=True)],
            active_collection_id="result-1",
        ),
        summary="此前已确认两人出行。",
        intents=["SEARCH_TRAIN", "QUERY_POLICY"],
        requested_attributes=["ARRIVAL_TIME"],
        trip=TripContext(
            plan_id="plan-1",
            revision=4,
            passengers=["本人", "小王"],
            segments=[{"position": 1, "origin": "武汉", "destination": "上海"}],
            preferences={"seat_type": "SECOND_CLASS"},
        ),
        knowledge_items=[
            KnowledgeEvidence(
                chunk_id="chunk-1",
                version="2026.1",
                content="退票规定相关条款",
                citation="《铁路旅客运输规程》第1条",
                relevance=0.91,
                related_intents=["QUERY_POLICY"],
                topics=["退票"],
            )
        ],
        budget_tokens=MAX_CONTEXT_TOKENS,
    )
    bundle = build_context(request, now=NOW)
    assert MAX_CONTEXT_TOKENS == 13000
    assert MAX_RECENT_TURNS == 12
    assert set(bundle.sections) == {
        "SYSTEM", "CONVERSATION", "TASK", "TRIP", "TOOL", "KNOWLEDGE"
    }
    assert bundle.estimated_tokens <= 13000
    assert bundle.budget_tokens == 13000
    assert "工具" in bundle.sections["SYSTEM"]
    assert "模拟交易" in bundle.sections["SYSTEM"]
    assert "数据" in bundle.sections["SYSTEM"]
    assert "SEARCH_TRAIN" in bundle.sections["TASK"]
    assert "武汉" in bundle.sections["TASK"]
    assert "op-keep-1" in bundle.sections["TASK"]
    assert "return_date" in bundle.sections["TASK"]
    assert "plan-1" in bundle.sections["TRIP"]
    assert '"revision":4' in bundle.sections["TRIP"].replace(" ", "")
    assert "小王" in bundle.sections["TRIP"]
    assert "SECOND_CLASS" in bundle.sections["TRIP"]
    assert "C2" in bundle.sections["TOOL"]
    assert "check_availability" in bundle.sections["TOOL"]
    assert "requires_revalidation" in bundle.sections["TOOL"]
    assert "LOCAL_SIMULATED" in bundle.sections["TOOL"] or "result-1" in bundle.sections["TOOL"]
    assert "chunk-1" in bundle.sections["KNOWLEDGE"]
    assert "2026.1" in bundle.sections["KNOWLEDGE"]
    assert "《铁路旅客运输规程》第1条" in bundle.sections["KNOWLEDGE"]
    assert "此前已确认两人出行" in bundle.sections["CONVERSATION"]
    assert [item.content for item in bundle.messages] == [
        "用户第1轮问题", "助手第1轮回答", "用户第2轮问题", "助手第2轮回答"
    ]
    rendered = render_context_sections(bundle)
    assert "【上下文来源：SYSTEM】" in rendered
    assert "【上下文来源：TASK】" in rendered
    assert "【本轮业务语义解析" not in rendered


def test_more_than_12_turns_rolls_early_turns_into_summary() -> None:
    messages = _messages(14)
    captured: dict[str, Any] = {}

    def summarizer(previous: str | None, old: list[ContextMessage]) -> str:
        captured["previous"] = previous
        captured["old"] = list(old)
        return "早期两轮摘要：已确认武汉出发。"

    request = ContextRequest(
        input_text=messages[-1].content,
        messages=messages,
        working_memory=_working(),
        summary="更早的旧摘要",
        intents=["SEARCH_TRAIN"],
    )
    bundle = build_context(request, summarizer=summarizer, now=NOW)
    assert bundle.summary_failed is False
    assert bundle.summary_updated is True
    assert bundle.summary == "早期两轮摘要：已确认武汉出发。"
    assert len(bundle.messages) == 24
    assert bundle.messages[0].content == "用户第3轮问题"
    assert bundle.omitted_message_count == 4
    assert len(captured["old"]) == 4
    assert captured["old"][0].content == "用户第1轮问题"
    assert captured["previous"] == "更早的旧摘要"
    assert "早期两轮摘要" in bundle.sections["CONVERSATION"]
    assert bundle.estimated_tokens <= bundle.budget_tokens


def test_summary_failure_preserves_original_messages_and_previous_summary() -> None:
    messages = _messages(14)

    def failing_summarizer(previous: str | None, old: list[ContextMessage]) -> str:
        raise RuntimeError("summary backend down")

    request = ContextRequest(
        input_text=messages[-1].content,
        messages=messages,
        working_memory=_working(),
        summary="旧摘要保持不变",
        intents=["SEARCH_TRAIN"],
    )
    bundle = build_context(request, summarizer=failing_summarizer, now=NOW)
    assert bundle.summary_failed is True
    assert bundle.summary_updated is False
    assert bundle.summary == "旧摘要保持不变"
    assert bundle.degraded is True
    assert len(bundle.messages) == 28
    assert bundle.messages[0].content == "用户第1轮问题"
    assert bundle.omitted_message_count == 0
    assert "武汉" in bundle.sections["TASK"]
    assert "op-keep-1" in bundle.sections["TASK"]
    assert "旧摘要保持不变" in bundle.sections["CONVERSATION"]


def test_over_budget_trims_history_tools_and_knowledge_but_protects_protected_items() -> None:
    messages = _messages(8)
    long_history = [
        ContextMessage(role=item.role, content=(item.content + "详细历史" * 40))
        for item in messages[:-1]
    ]
    long_history.append(
        ContextMessage(role="user", content="本轮输入：请保留第二趟到达时间，最晚12点到")
    )
    knowledge = [
        KnowledgeEvidence(
            chunk_id=f"chunk-{index}",
            version="v1",
            content=("高相关退票证据" if index == 0 else "低相关条款") * 60,
            citation=f"引用-{index}",
            relevance=0.95 if index == 0 else 0.2,
            related_intents=["QUERY_POLICY"],
            topics=["退票" if index == 0 else "行李"],
        )
        for index in range(6)
    ]
    request = ContextRequest(
        input_text=long_history[-1].content,
        messages=long_history,
        working_memory=_working(),
        session_memory=SessionMemory(
            display_collections=[_display_collection()],
            active_collection_id="result-1",
        ),
        summary=None,
        intents=["QUERY_POLICY", "SEARCH_TRAIN"],
        knowledge_items=knowledge,
        budget_tokens=900,
    )
    bundle = build_context(request, now=NOW)
    assert bundle.messages[-1].content == long_history[-1].content
    assert "最晚12点到" in bundle.sections["TASK"]
    assert "op-keep-1" in bundle.sections["TASK"]
    assert "chunk-0" in bundle.sections["KNOWLEDGE"]
    assert "chunk-5" not in bundle.sections["KNOWLEDGE"]
    # 受保护的最高相关证据正文完整保留；保护项仍超预算时明确标记而不是压坏内容。
    assert knowledge[0].content in bundle.sections["KNOWLEDGE"]
    assert bundle.trimmed
    assert bundle.degraded is True
    assert bundle.over_budget is True
    assert "protected_over_budget" in bundle.trimmed


def test_unrelated_knowledge_dropped_when_resuming_and_summary_cannot_override_fact() -> None:
    knowledge = [
        KnowledgeEvidence(
            chunk_id="policy-refund",
            version="v1",
            content="退票条款正文",
            citation="退票条款",
            relevance=0.99,
            related_intents=["QUERY_POLICY"],
            topics=["退票"],
        )
    ]
    resume = ContextRequest(
        input_text="继续刚才的行程规划",
        messages=[ContextMessage(role="user", content="继续刚才的行程规划")],
        working_memory=_working(),
        summary="摘要误称出发地是北京",
        intents=["RESUME_TASK"],
        knowledge_items=knowledge,
    )
    bundle = build_context(resume, now=NOW)
    assert "退票条款正文" not in bundle.sections["KNOWLEDGE"]
    task = bundle.sections["TASK"]
    assert '"value":"武汉"' in task.replace(" ", "")
    assert "北京" not in task
    assert "结合结构化状态" in bundle.sections["CONVERSATION"]

    policy = ContextRequest(
        input_text="退票规定是什么",
        messages=[ContextMessage(role="user", content="退票规定是什么")],
        working_memory=_working(),
        intents=["QUERY_POLICY"],
        knowledge_items=knowledge,
    )
    policy_bundle = build_context(policy, now=NOW)
    assert "policy-refund" in policy_bundle.sections["KNOWLEDGE"]
    assert "退票条款正文" in policy_bundle.sections["KNOWLEDGE"]
    assert policy_bundle.estimated_tokens <= policy_bundle.budget_tokens


def test_token_estimate_counts_chinese_and_ascii_conservatively() -> None:
    assert estimate_tokens("武汉") == 2
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("") == 0
