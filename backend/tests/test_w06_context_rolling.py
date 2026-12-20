from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.conversation.context_builder import (
    ContextMessage,
    ContextRequest,
    KnowledgeEvidence,
    build_context,
)
from app.conversation.context_sections import deterministic_summary
from app.conversation.state_models import (
    PendingOperation,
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


def _working() -> WorkingMemory:
    return WorkingMemory(
        turn=3,
        active_focus={"kind": "PLAN", "reference": "plan-1"},
        slots={
            "PLAN": {
                "constraint": TrackedSlot(
                    field="constraint", value="最晚12点到", source="USER_EXPLICIT",
                    priority=50, turn=3, target="PLAN",
                )
            }
        },
        pending_operation=PendingOperation(
            operation_id="op-keep-1",
            operation_type="BOOK_TICKET",
            status="PENDING",
            targets=[{"passenger": "本人"}],
            quote={"amount_fen": 12300},
            expires_at=(NOW + timedelta(minutes=5)).isoformat(),
        ),
    )


def test_turns_13_14_15_summarize_only_newly_evicted_messages() -> None:
    summary: str | None = None
    cursor = 0
    calls: list[tuple[str | None, list[str]]] = []
    all_messages = _messages(15)
    for turn in (13, 14, 15):
        current = all_messages[: turn * 2]

        def summarizer(
            previous: str | None,
            old: list[ContextMessage],
            *_,
        ) -> str:
            calls.append((previous, [item.content for item in old]))
            joined = "；".join(item.content for item in old)
            return f"{previous}；{joined}" if previous else joined

        request = ContextRequest(
            input_text=current[-1].content,
            messages=current,
            working_memory=_working(),
            session_memory=SessionMemory(summarized_message_count=cursor),
            summary=summary,
            intents=["SEARCH_TRAIN"],
        )
        bundle = build_context(request, summarizer=summarizer, now=NOW)
        assert bundle.summary_updated is True
        assert len(bundle.messages) == 24
        assert bundle.messages[0].content == f"用户第{turn - 11}轮问题"
        assert bundle.omitted_message_count == (turn - 12) * 2
        summary = bundle.summary
        cursor = bundle.summary_cursor
        assert cursor == (turn - 12) * 2

    assert [old for _prev, old in calls] == [
        ["用户第1轮问题", "助手第1轮回答"],
        ["用户第2轮问题", "助手第2轮回答"],
        ["用户第3轮问题", "助手第3轮回答"],
    ]
    assert calls[1][0] is not None and "用户第1轮问题" in calls[1][0]
    assert summary is not None
    assert summary.count("用户第1轮问题") == 1
    assert summary.count("用户第2轮问题") == 1
    assert summary.count("用户第3轮问题") == 1


def test_deterministic_summary_drops_oldest_and_keeps_newest_messages() -> None:
    previous = "最旧开头标记" + "旧摘要内容" * 60
    newest = [
        ContextMessage(role="user", content="最新移出的问题"),
        ContextMessage(role="assistant", content="最新移出的回答"),
    ]
    text = deterministic_summary(previous, newest, max_chars=120)
    assert len(text) <= 120
    assert "最新移出的问题" in text
    assert "最新移出的回答" in text
    assert "最旧开头标记" not in text


def test_over_budget_summary_failure_restores_popped_messages_and_keeps_cursor() -> None:
    messages = _messages(8)
    long_messages = [
        ContextMessage(role=item.role, content=item.content + "详细历史" * 20)
        for item in messages[:-1]
    ]
    long_messages.append(ContextMessage(role="user", content="当前输入完整保留"))
    original = [item.content for item in long_messages]

    def failing(previous: str | None, old: list[ContextMessage]) -> str:
        raise RuntimeError("backend down")

    request = ContextRequest(
        input_text="当前输入完整保留",
        messages=long_messages,
        working_memory=_working(),
        session_memory=SessionMemory(summarized_message_count=0),
        summary="旧摘要保持不变",
        intents=["SEARCH_TRAIN"],
        budget_tokens=400,
    )
    bundle = build_context(request, summarizer=failing, now=NOW)
    assert bundle.summary_failed is True
    assert bundle.summary == "旧摘要保持不变"
    assert bundle.summary_cursor == 0
    assert bundle.omitted_message_count == 0
    assert [item.content for item in bundle.messages] == original
    assert "旧摘要保持不变" in bundle.sections["CONVERSATION"]
    assert bundle.degraded is True
    assert "summary_failed_keep_original" in bundle.trimmed


def test_unrelated_history_is_trimmed_before_dropping_relevant_evidence() -> None:
    history = [
        ContextMessage(role=item.role, content=item.content + "冗长历史" * 30)
        for item in _messages(6)[:-1]
    ]
    current_input = "本轮请回答退票问题"
    history.append(ContextMessage(role="user", content=current_input))
    knowledge = [
        KnowledgeEvidence(
            chunk_id=f"chunk-{index}",
            version="v1",
            content=f"必要证据{index}正文" * 8,
            citation=f"证据{index}",
            relevance=0.9 - index * 0.1,
            related_intents=["QUERY_POLICY"],
            topics=["退票"],
        )
        for index in range(2)
    ]
    request = ContextRequest(
        input_text=current_input,
        messages=history,
        working_memory=WorkingMemory(),
        summary=None,
        intents=["QUERY_POLICY"],
        knowledge_items=knowledge,
        budget_tokens=1000,
    )
    bundle = build_context(
        request, summarizer=lambda previous, old: "简短历史摘要", now=NOW
    )
    assert bundle.estimated_tokens <= 1000
    assert bundle.over_budget is False
    assert "history_summarized_over_budget" in bundle.trimmed
    assert "knowledge_trimmed_to_top_evidence" not in bundle.trimmed
    assert "chunk-0" in bundle.sections["KNOWLEDGE"]
    assert "chunk-1" in bundle.sections["KNOWLEDGE"]
    assert bundle.messages[-1].content == current_input
    assert len(bundle.messages) < len(history)


def test_protected_items_stay_complete_and_low_relevance_trimmed_first() -> None:
    history = [
        ContextMessage(role=item.role, content=item.content + "冗长历史" * 30)
        for item in _messages(6)[:-1]
    ]
    current_input = "本轮输入：请保留第二趟到达时间，最晚12点到"
    history.append(ContextMessage(role="user", content=current_input))
    evidence_full = "必要证据完整正文" * 12
    knowledge = [
        KnowledgeEvidence(
            chunk_id="low",
            version="v1",
            content="低相关条款正文" * 20,
            citation="低相关",
            relevance=0.2,
            related_intents=["SEARCH_TRAIN"],
            topics=["退票"],
        ),
        KnowledgeEvidence(
            chunk_id="top",
            version="v1",
            content=evidence_full,
            citation="高相关",
            relevance=0.95,
            related_intents=["SEARCH_TRAIN"],
            topics=["退票"],
        ),
    ]
    request = ContextRequest(
        input_text=current_input,
        messages=history,
        working_memory=_working(),
        summary=None,
        intents=["SEARCH_TRAIN"],
        knowledge_items=knowledge,
        budget_tokens=260,
    )
    bundle = build_context(request, now=NOW)
    assert bundle.over_budget is True
    assert bundle.degraded is True
    assert "protected_over_budget" in bundle.trimmed
    assert "knowledge_trimmed_to_top_evidence" in bundle.trimmed
    assert "low" not in bundle.sections["KNOWLEDGE"]
    assert "top" in bundle.sections["KNOWLEDGE"]
    assert evidence_full in bundle.sections["KNOWLEDGE"]
    assert "…" not in bundle.sections["KNOWLEDGE"]
    assert bundle.messages[-1].content == current_input
    assert "最晚12点到" in bundle.sections["TASK"]
    assert "op-keep-1" in bundle.sections["TASK"]
    assert bundle.trimmed.count("protected_over_budget") == 1
