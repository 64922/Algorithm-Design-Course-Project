"""六类来源上下文构建、约 13000 Tokens 预算与滚动摘要。

六类来源：系统指令、会话、任务、行程、工具结果/候选、知识证据。
近期原文超过 12 轮或超出预算时仅摘要移出窗口的早期消息；摘要失败保留原文；
裁剪时优先保护当前输入、有效约束、必要证据与待确认信息。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from app.conversation.context_sections import (
    MAX_CONTEXT_TOKENS,
    MAX_RECENT_TURNS,
    MAX_TOOL_ITEMS,
    SOURCE_NAMES,
    SUMMARY_MAX_CHARS,
    SYSTEM_SECTION,
    _assemble_sections,
    _deterministic_summary,
    _select_knowledge,
    _split_turns,
    _total_tokens,
    estimate_tokens,
    render_sections_dict,
)
from app.conversation.state_tracker import SessionMemory, WorkingMemory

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
    budget_tokens: int = Field(default=MAX_CONTEXT_TOKENS, ge=128)
    recent_turn_limit: int = Field(default=MAX_RECENT_TURNS, ge=1)


class ContextBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sections: dict[str, str]
    messages: list[ContextMessage]
    summary: str | None = None
    summary_updated: bool = False
    summary_failed: bool = False
    degraded: bool = False
    estimated_tokens: int = 0
    budget_tokens: int = MAX_CONTEXT_TOKENS
    recent_turn_count: int = 0
    omitted_message_count: int = 0
    trimmed: list[str] = Field(default_factory=list)


def render_context_sections(bundle: ContextBundle) -> str:
    return render_sections_dict(bundle.sections)


def build_context(
    request: ContextRequest,
    *,
    summarizer: Summarizer | None = None,
    now: datetime | None = None,
) -> ContextBundle:
    current_now = now or datetime.now(UTC)
    messages = list(request.messages)
    trimmed: list[str] = []
    summary = request.summary.strip() if isinstance(request.summary, str) else request.summary
    summary_updated = False
    summary_failed = False
    omitted = 0

    turns = _split_turns(messages)
    recent_limit = request.recent_turn_limit
    if len(turns) > recent_limit:
        old_messages = [item for turn in turns[:-recent_limit] for item in turn]
        kept_messages = [item for turn in turns[-recent_limit:] for item in turn]
        try:
            make_summary = summarizer or _deterministic_summary
            candidate = make_summary(summary, old_messages)
            if not isinstance(candidate, str) or not candidate.strip():
                raise ValueError("empty summary")
            summary = candidate.strip()
            summary_updated = True
            messages = kept_messages
            omitted = len(old_messages)
        except Exception:
            summary_failed = True
            trimmed.append("summary_failed_keep_original")

    knowledge = _select_knowledge(
        request.knowledge_items,
        intents=request.intents,
        input_text=request.input_text,
    )
    working = request.working_memory
    tool_limit = MAX_TOOL_ITEMS
    compact_tool = False

    def assemble() -> dict[str, str]:
        return _assemble_sections(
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
    total = _total_tokens(sections, messages)

    while total > request.budget_tokens and len(knowledge) > 1:
        knowledge = knowledge[:1]
        trimmed.append("knowledge_trimmed_to_top_evidence")
        sections = assemble()
        total = _total_tokens(sections, messages)

    if total > request.budget_tokens and tool_limit > 1:
        tool_limit = 1
        compact_tool = True
        trimmed.append("tool_candidates_trimmed")
        sections = assemble()
        total = _total_tokens(sections, messages)

    if total > request.budget_tokens and len(messages) > 1:
        overflow: list[ContextMessage] = []
        while total > request.budget_tokens and len(messages) > 1:
            overflow.append(messages.pop(0))
            sections = assemble()
            total = _total_tokens(sections, messages)
        if overflow:
            try:
                make_summary = summarizer or _deterministic_summary
                candidate = make_summary(summary, overflow)
                if not isinstance(candidate, str) or not candidate.strip():
                    raise ValueError("empty summary")
                summary = candidate.strip()
                summary_updated = True
                trimmed.append("history_summarized_over_budget")
            except Exception:
                summary_failed = True
                trimmed.append("history_trimmed_over_budget")
            sections = assemble()
            total = _total_tokens(sections, messages)

    if total > request.budget_tokens and summary:
        while total > request.budget_tokens and summary:
            keep = max(0, len(summary) // 2)
            summary = summary[:keep] if keep >= 8 else None
            sections = assemble()
            total = _total_tokens(sections, messages)
        trimmed.append("summary_compacted_to_budget")

    if total > request.budget_tokens and knowledge:
        for cap in (240, 120, 60, 24):
            knowledge = [
                item.model_copy(
                    update={
                        "content": item.content[:cap]
                        + ("…" if len(item.content) > cap else "")
                    }
                )
                for item in knowledge
            ]
            sections = assemble()
            total = _total_tokens(sections, messages)
            if total <= request.budget_tokens:
                break
        trimmed.append("evidence_content_compacted")

    # 最后兜底：优先保护当前输入、约束、证据与待确认信息；仅裁剪超长输入尾部。
    if total > request.budget_tokens and messages:
        last = messages[-1]
        if len(last.content) > 20:
            allowed = max(10, len(last.content) // 2)
            while total > request.budget_tokens and allowed >= 10:
                shortened = last.content[:allowed] + "…"
                messages[-1] = ContextMessage(role=last.role, content=shortened)
                request = request.model_copy(update={"input_text": shortened})
                sections = assemble()
                total = _total_tokens(sections, messages)
                allowed //= 2
            trimmed.append("input_truncated_last_resort")
            total = _total_tokens(sections, messages)

    recent_turns = len(_split_turns(messages))
    return ContextBundle(
        sections=sections,
        messages=messages,
        summary=summary,
        summary_updated=summary_updated,
        summary_failed=summary_failed,
        degraded=summary_failed or bool(trimmed),
        estimated_tokens=total,
        budget_tokens=request.budget_tokens,
        recent_turn_count=recent_turns,
        omitted_message_count=omitted,
        trimmed=list(dict.fromkeys(trimmed)),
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
