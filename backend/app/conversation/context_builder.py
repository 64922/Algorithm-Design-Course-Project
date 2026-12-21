"""六类来源上下文构建、约 13000 Tokens 预算与滚动摘要。

六类来源：系统指令、会话、任务、行程、工具结果/候选、知识证据。
近期原文超过 12 轮或超出预算时仅摘要新移出窗口的早期消息；摘要失败保留原文并
不推进游标；裁剪时优先裁剪无关历史与低相关项，保护当前输入、有效约束、必要证据
与待确认信息，保护项仍超预算时明确标记 degraded/over_budget，不破坏保护内容。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.conversation.context_sections import (
    MAX_CONTEXT_TOKENS,
    MAX_KNOWLEDGE_ITEMS,
    MAX_RECENT_TURNS,
    MAX_TOOL_ITEMS,
    SOURCE_NAMES,
    SUMMARY_MAX_CHARS,
    SYSTEM_SECTION,
    assemble_sections,
    bound_summary_text,
    deterministic_summary,
    estimate_tokens,
    render_sections_dict,
    select_knowledge,
    split_turns,
    total_tokens,
)
from app.conversation.state_models import SessionMemory, WorkingMemory

Summarizer = Callable[[str | None, list["ContextMessage"]], str]


class ContextMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str


class TripContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    passengers: list[str] = Field(default_factory=list)
    segments: list[JsonValue] = Field(default_factory=list)
    preferences: dict[str, JsonValue] = Field(default_factory=dict)


class KnowledgeEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=64)
    content: str
    citation: str = Field(default="", max_length=200)
    relevance: float = Field(default=0.0, ge=0.0, le=1.0)
    related_intents: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    evidence_id: str | None = Field(default=None, max_length=16)
    publisher: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=500)
    section: str = Field(default="", max_length=300)
    location: str = Field(default="", max_length=200)
    verified_at: str | None = Field(default=None, max_length=32)


class ContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_text: str
    messages: list[ContextMessage] = Field(default_factory=list)
    working_memory: WorkingMemory = Field(default_factory=WorkingMemory)
    session_memory: SessionMemory = Field(default_factory=SessionMemory)
    summary: str | None = None
    intents: list[str] = Field(default_factory=list)
    requested_attributes: list[str] = Field(default_factory=list)
    trip: TripContext | None = None
    knowledge_items: list[KnowledgeEvidence] = Field(default_factory=list)
    knowledge_instruction: str = ""
    max_knowledge_items: int = Field(default=MAX_KNOWLEDGE_ITEMS, ge=1, le=10)
    budget_tokens: int = Field(default=MAX_CONTEXT_TOKENS, ge=128)
    recent_turn_limit: int = Field(default=MAX_RECENT_TURNS, ge=1)


class ContextBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sections: dict[str, str]
    messages: list[ContextMessage]
    knowledge_items: list[KnowledgeEvidence] = Field(default_factory=list)
    summary: str | None = None
    summary_updated: bool = False
    summary_failed: bool = False
    degraded: bool = False
    estimated_tokens: int = 0
    budget_tokens: int = MAX_CONTEXT_TOKENS
    recent_turn_count: int = 0
    omitted_message_count: int = 0
    summary_cursor: int = 0
    over_budget: bool = False
    trimmed: list[str] = Field(default_factory=list)


def render_context_sections(bundle: ContextBundle) -> str:
    return render_sections_dict(bundle.sections)


def _make_summary(
    summarizer: Summarizer | None,
    previous: str | None,
    messages: list[ContextMessage],
) -> str:
    make_summary = summarizer or deterministic_summary
    candidate = make_summary(previous, messages)
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError("empty summary")
    return bound_summary_text(candidate.strip(), max_chars=SUMMARY_MAX_CHARS)


def build_context(
    request: ContextRequest,
    *,
    summarizer: Summarizer | None = None,
    now: datetime | None = None,
) -> ContextBundle:
    current_now = now or datetime.now(UTC)
    original_messages = list(request.messages)
    cursor = min(
        max(0, request.session_memory.summarized_message_count),
        len(original_messages),
    )
    active_messages = original_messages[cursor:]
    messages = active_messages
    trimmed: list[str] = []
    summary = request.summary.strip() if isinstance(request.summary, str) else request.summary
    summary_updated = False
    summary_failed = False

    turns = split_turns(messages)
    recent_limit = request.recent_turn_limit
    if len(turns) > recent_limit:
        old_messages = [item for turn in turns[:-recent_limit] for item in turn]
        kept_messages = [item for turn in turns[-recent_limit:] for item in turn]
        try:
            candidate = _make_summary(summarizer, summary, old_messages)
            summary = candidate
            summary_updated = True
            cursor += len(old_messages)
            messages = kept_messages
        except Exception:
            summary_failed = True
            messages = list(original_messages)
            trimmed.append("summary_failed_keep_original")

    knowledge = select_knowledge(
        request.knowledge_items,
        intents=request.intents,
        input_text=request.input_text,
        limit=request.max_knowledge_items,
    )
    working = request.working_memory
    tool_limit = MAX_TOOL_ITEMS
    compact_tool = False

    def assemble() -> dict[str, str]:
        return assemble_sections(
            request,
            working=working,
            summary=summary,
            summary_failed=summary_failed,
            knowledge=knowledge,
            now=current_now,
            tool_item_limit=tool_limit,
            compact_tool=compact_tool,
        )

    sections = assemble()
    total = total_tokens(sections, messages)

    # 1. 超出预算时优先裁剪无关历史；先尝试把移出部分并入摘要，失败则完整恢复。
    if total > request.budget_tokens and len(messages) > 1 and not summary_failed:
        overflow: list[ContextMessage] = []
        while total > request.budget_tokens and len(messages) > 1:
            overflow.append(messages.pop(0))
            sections = assemble()
            total = total_tokens(sections, messages)
        if overflow:
            try:
                summary = _make_summary(summarizer, summary, overflow)
                cursor += len(overflow)
                summary_updated = True
                trimmed.append("history_summarized_over_budget")
            except Exception:
                summary_failed = True
                messages = overflow + messages
                trimmed.append("summary_failed_keep_original")
            sections = assemble()
            total = total_tokens(sections, messages)

    # 2. 压缩重复/冗长工具候选（保留稳定标识与位置映射）。
    if total > request.budget_tokens and (tool_limit > 1 or not compact_tool):
        tool_limit = 1
        compact_tool = True
        trimmed.append("tool_candidates_trimmed")
        sections = assemble()
        total = total_tokens(sections, messages)

    # 3. 低相关证据裁剪，只保留最高相关证据且不压缩其正文。
    if total > request.budget_tokens and len(knowledge) > 1:
        knowledge = knowledge[:1]
        trimmed.append("knowledge_trimmed_to_top_evidence")
        sections = assemble()
        total = total_tokens(sections, messages)

    # 4. 摘要仅作辅助，可在预算紧张时压缩；保留最新摘要内容并降级标记。
    if total > request.budget_tokens and summary and not summary_failed:
        while total > request.budget_tokens and summary:
            keep = max(0, len(summary) // 2)
            summary = summary[-keep:] if keep >= 8 else None
            sections = assemble()
            total = total_tokens(sections, messages)
        trimmed.append("summary_compacted_to_budget")

    # 5. 保护项（当前输入、约束/待确认、最高相关证据）不截断；仍超预算时如实标记。
    over_budget = total > request.budget_tokens
    if over_budget:
        trimmed.append("protected_over_budget")
    sections = assemble()
    total = total_tokens(sections, messages)

    recent_turns = len(split_turns(messages))
    unique_trimmed = list(dict.fromkeys(trimmed))
    return ContextBundle(
        sections=sections,
        messages=messages,
        knowledge_items=list(knowledge),
        summary=summary,
        summary_updated=summary_updated,
        summary_failed=summary_failed,
        degraded=summary_failed or bool(unique_trimmed) or over_budget,
        estimated_tokens=total,
        budget_tokens=request.budget_tokens,
        recent_turn_count=recent_turns,
        omitted_message_count=len(original_messages) - len(messages),
        summary_cursor=cursor,
        over_budget=over_budget,
        trimmed=unique_trimmed,
    )


__all__ = [
    "ContextBundle",
    "ContextMessage",
    "ContextRequest",
    "KnowledgeEvidence",
    "MAX_CONTEXT_TOKENS",
    "MAX_RECENT_TURNS",
    "SOURCE_NAMES",
    "SUMMARY_MAX_CHARS",
    "SYSTEM_SECTION",
    "Summarizer",
    "TripContext",
    "build_context",
    "estimate_tokens",
    "render_context_sections",
]
