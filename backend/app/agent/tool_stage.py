"""标准执行路径中的工具阶段：状态绑定、确定性规划、统一校验与调度、结果上下文。"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.agent.confirmation_stage import (
    ConfirmationStageOutcome,
    execute_confirmation_stage,
    invalidate_after_plan_change,
)
from app.agent.context_binding import build_agent_context
from app.agent.knowledge_stage import (
    build_knowledge_qa_context,
    qa_knowledge_items,
    resolution_for_turn,
    sanitize_knowledge_outcomes,
)
from app.agent.railway_source_stage import (
    build_failure_source_update,
    merge_source_notices,
    prepare_turn_source,
)
from app.agent.repository import RunContext
from app.agent.state import RunGone
from app.agent.state_stage import load_conversation_binding
from app.agent.task_graph import TaskDefinition, TaskGraph, TaskGraphError
from app.agent.ticketing_context import (
    load_change_candidate_scope,
    load_order_scope,
    load_ticket_scope,
)
from app.agent.tool_context import build_rejected_plan_context, build_tool_context_text
from app.agent.tool_outcome import TaskExecutionOutcome
from app.agent.tool_planner import DeterministicToolPlanner, TaskPlanner
from app.agent.tool_registry import ToolRegistry
from app.agent.tool_scheduler import EmitCallback, ToolScheduler
from app.agent.tool_state_records import build_tool_state_records
from app.conversation.context_builder import KnowledgeEvidence
from app.conversation.display_refs import DisplayCollection
from app.conversation.state_models import PendingOperation
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.planning.canvas import CanvasData
from app.planning.result_sets import PlanningResultSet
from app.rag.qa_contracts import KnowledgeQaContext
from app.rag.retrieval_analysis import (
    RetrievalAnalysisSnapshot,
    snapshot_from_failure,
    snapshot_from_output,
)
from app.rag.tool_schemas import SearchRailwayKnowledgeOutput
from app.railway.enums import DataSource

logger = logging.getLogger("railmind")
_TOPIC_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}")


@dataclass(frozen=True)
class ToolStageOutcome:
    context_text: str = ""
    cancelled: bool = False
    knowledge_items: tuple[KnowledgeEvidence, ...] = ()
    knowledge_qa: KnowledgeQaContext | None = None
    knowledge_only: bool = False
    display_collections: tuple[DisplayCollection, ...] = ()
    pending_operations: tuple[PendingOperation, ...] = ()
    canvas: CanvasData | None = None
    focus_updates: dict[str, Any] = field(default_factory=dict)
    planning_sets: tuple[PlanningResultSet, ...] = ()
    pending_operation_update: PendingOperation | None = None
    order_refs: tuple[dict[str, Any], ...] = ()
    retrieval_snapshot: RetrievalAnalysisSnapshot | None = None


def _retrieval_snapshot_from_outcomes(
    outcomes: Sequence[TaskExecutionOutcome],
    resolution: Any,
) -> RetrievalAnalysisSnapshot | None:
    fallback_original = (
        str(resolution.original_query) if resolution is not None else ""
    )
    fallback_resolved = (
        str(resolution.resolved_query) if resolution is not None else fallback_original
    )
    conditions = dict(resolution.conditions) if resolution is not None else {}
    for outcome in outcomes:
        if outcome.task.tool != "search_railway_knowledge":
            continue
        params = outcome.task.params if isinstance(outcome.task.params, dict) else {}
        raw_original = params.get("original_query")
        raw_resolved = params.get("resolved_query")
        original = raw_original if isinstance(raw_original, str) else fallback_original
        resolved = raw_resolved if isinstance(raw_resolved, str) else fallback_resolved
        if isinstance(outcome.result, SearchRailwayKnowledgeOutput):
            return snapshot_from_output(
                outcome.result,
                original_query=original,
                resolved_query=resolved,
            )
        error = outcome.error
        code = error.code if error is not None else "KNOWLEDGE_SEARCH_FAILED"
        message = (
            error.message if error is not None else "知识检索处理失败，请稍后重试"
        )
        retryable = error.retryable if error is not None else True
        status = "UNAVAILABLE" if ("UNAVAILABLE" in code or "INDEX" in code) else "FAILED"
        return snapshot_from_failure(
            status=status,
            error_code=code,
            error_message=message,
            retryable=retryable,
            original_query=original,
            resolved_query=resolved,
            conditions=conditions,
        )
    return None


def evidence_relevance(rerank_score: float | None) -> float:
    """由真实 rerank_score 经明确 logistic 归一化到 0..1；缺失时为 0，不伪造排序。"""
    if rerank_score is None or not math.isfinite(rerank_score):
        return 0.0
    if rerank_score >= 0:
        value = 1.0 / (1.0 + math.exp(-min(rerank_score, 60.0)))
    else:
        exp_value = math.exp(max(rerank_score, -60.0))
        value = exp_value / (1.0 + exp_value)
    return round(max(0.0, min(1.0, value)), 4)


def _evidence_topics(title: str, section: str, category: str) -> list[str]:
    topics: list[str] = []
    for raw in (category, title, section):
        for token in _TOPIC_TOKEN_RE.findall(raw or ""):
            if token not in topics:
                topics.append(token)
    return topics[:12]


def extract_knowledge_evidence(
    outcomes: Sequence[TaskExecutionOutcome],
    *,
    intents: Sequence[str],
) -> tuple[KnowledgeEvidence, ...]:
    """从真实知识工具输出严格提取证据；失败、空结果或字段不合法不伪造。"""
    actual_intents = list(dict.fromkeys(intents))
    items: list[KnowledgeEvidence] = []
    for outcome in outcomes:
        if outcome.task.tool != "search_railway_knowledge":
            continue
        if outcome.result is None or outcome.status != "COMPLETED":
            continue
        payload = outcome.result.model_dump(mode="json")
        if payload.get("status") != "SUCCESS":
            continue
        try:
            output = SearchRailwayKnowledgeOutput.model_validate(payload)
        except ValidationError:
            continue
        if output.data is None:
            continue
        for evidence in output.data.items[:5]:
            content = evidence.content.strip()
            if not content:
                continue
            citation = " ".join(
                part
                for part in (
                    evidence.title,
                    evidence.section,
                    evidence.location,
                )
                if isinstance(part, str) and part.strip()
            )[:200]
            items.append(
                KnowledgeEvidence(
                    chunk_id=str(evidence.chunk_id),
                    version=evidence.version,
                    content=content[:2000],
                    citation=citation,
                    relevance=evidence_relevance(evidence.rerank_score),
                    related_intents=list(actual_intents),
                    topics=_evidence_topics(
                        evidence.title, evidence.section, evidence.category
                    ),
                )
            )
    return tuple(items)


def _rejected(code: str, message: str | None = None) -> ToolStageOutcome:
    return ToolStageOutcome(context_text=build_rejected_plan_context(TaskGraphError(code, message)))


def _raw_user_text(parse_result: object | None, context: RunContext) -> str:
    if isinstance(parse_result, ParseResult):
        return parse_result.raw_text
    raw = getattr(parse_result, "raw_text", None)
    if isinstance(raw, str):
        return raw
    return context.messages[-1].content if context.messages else ""


def _finalize_source_notice(
    notice: dict[str, Any] | None,
    record: dict[str, Any] | None,
    effective_source: DataSource,
) -> dict[str, Any] | None:
    if notice is None:
        return None
    finalized = dict(notice)
    finalized["effective_source"] = effective_source.value
    finalized["pending_switch"] = bool(
        record.get("pending_switch")
        if record is not None
        else bool(notice.get("pending_switch"))
    )
    return finalized


async def execute_tool_stage(
    *,
    database: Database,
    registry: ToolRegistry,
    planner: TaskPlanner | None,
    scheduler: ToolScheduler,
    run_id: uuid.UUID,
    context: RunContext,
    parse_result: ParseResult | None,
    emit: EmitCallback,
    cancel_event: asyncio.Event,
) -> ToolStageOutcome:
    online_configured = bool(getattr(registry, "online_railway_configured", False))
    if parse_result is None and not online_configured:
        return ToolStageOutcome()
    source_plan = None
    confirmation = ConfirmationStageOutcome()
    try:
        binding = load_conversation_binding(
            database,
            context.conversation_id,
            fallback_revision=context.state_revision,
        )
        source_plan = prepare_turn_source(
            binding.focus,
            _raw_user_text(parse_result, context),
            online_configured=online_configured,
        )
        knowledge_resolution = (
            resolution_for_turn(parse_result, context)
            if isinstance(parse_result, ParseResult)
            else None
        )
        confirmation = await execute_confirmation_stage(
            database=database,
            registry=registry,
            run_id=run_id,
            conversation_id=context.conversation_id,
            parse_result=parse_result,
            binding_focus=binding.focus,
            allow_write_tools=context.allow_write_tools,
            emit=emit,
            cancel_event=cancel_event,
        )
        if confirmation.cancelled:
            return ToolStageOutcome(cancelled=True)
        if confirmation.blocked:
            return ToolStageOutcome(context_text=confirmation.blocked_plan_context)
        order_ids, order_references = load_order_scope(database)
        ticket_ids, ticket_scope = load_ticket_scope(database)
        clock_source = getattr(registry, "clock", None)
        scope_now = clock_source() if callable(clock_source) else None
        change_candidate_ids, change_candidates = load_change_candidate_scope(
            database, now=scope_now if isinstance(scope_now, datetime) else None,
        )
        agent_context = build_agent_context(
            run_id,
            context.conversation_id,
            binding,
            allow_write_tools=context.allow_write_tools,
            knowledge_resolution=knowledge_resolution,
            cancel_event=cancel_event,
            railway_source=source_plan.effective_source.value,
            cancel_check=lambda: cancel_event.is_set(),
            order_ids=order_ids,
            order_references=order_references,
            ticket_ids=ticket_ids,
            ticket_scope=ticket_scope,
            change_candidate_ids=change_candidate_ids,
            change_candidates=change_candidates,
        )
        planned = None
        if parse_result is not None:
            resolved_planner: TaskPlanner = planner or DeterministicToolPlanner()
            planned = resolved_planner.plan(
                parse_result, binding, registry, agent_context
            )
    except RunGone:
        raise
    except TaskGraphError as error:
        logger.warning(
            "工具规划校验拒绝 run_id=%s code=%s task_id=%s",
            run_id,
            error.code,
            error.task_id,
        )
        return ToolStageOutcome(context_text=build_rejected_plan_context(error))
    except SQLAlchemyError as error:
        logger.warning(
            "工具状态依赖不可用 run_id=%s error=%s", run_id, type(error).__name__
        )
        return _rejected("TOOL_DEPENDENCY_UNAVAILABLE")
    except Exception as error:
        logger.error(
            "工具规划阶段失败 run_id=%s error=%s", run_id, type(error).__name__
        )
        return _rejected("TOOL_EXECUTION_FAILED")
    tasks: list[TaskDefinition] = (
        list(planned.graph.tasks) if planned is not None else []
    )
    if source_plan is not None and source_plan.recovery_params is not None:
        recovery_tool = source_plan.recovery_tool or "search_trains"
        if not any(task.tool == recovery_tool for task in tasks):
            tasks.append(
                TaskDefinition(
                    task_id=recovery_tool,
                    tool=recovery_tool,
                    params=dict(source_plan.recovery_params),
                )
            )
    graph = TaskGraph(tasks=tasks)
    if not graph.tasks:
        record = source_plan.focus_record if source_plan is not None else None
        effective = (
            source_plan.effective_source
            if source_plan is not None
            else DataSource.LOCAL_SIMULATED
        )
        notice = _finalize_source_notice(
            source_plan.notice if source_plan is not None else None,
            record,
            effective,
        )
        confirmation_active = bool(
            confirmation.context_text
            or confirmation.pending_operation_update is not None
            or confirmation.order_refs
            or confirmation.focus_updates
        )
        if record is None and notice is None and not confirmation_active:
            return ToolStageOutcome()
        notice_text = (
            build_tool_context_text((), registry, source_notice=notice)
            if notice is not None
            else ""
        )
        focus_updates = {"railway_source": record} if record is not None else {}
        focus_updates.update(confirmation.focus_updates)
        return ToolStageOutcome(
            context_text=confirmation.context_text + notice_text,
            focus_updates=focus_updates,
            pending_operation_update=confirmation.pending_operation_update,
            order_refs=confirmation.order_refs,
        )
    try:
        outcome = await scheduler.execute(
            run_id,
            graph,
            agent_context,
            emit=emit,
            cancel_event=cancel_event,
        )
    except RunGone:
        raise
    except TaskGraphError as error:
        logger.warning(
            "工具计划校验拒绝 run_id=%s code=%s task_id=%s",
            run_id,
            error.code,
            error.task_id,
        )
        return ToolStageOutcome(context_text=build_rejected_plan_context(error))
    except SQLAlchemyError as error:
        logger.warning(
            "工具执行依赖不可用 run_id=%s error=%s", run_id, type(error).__name__
        )
        return _rejected("TOOL_DEPENDENCY_UNAVAILABLE")
    except Exception as error:
        logger.error(
            "工具执行阶段失败 run_id=%s error=%s", run_id, type(error).__name__
        )
        return _rejected("TOOL_EXECUTION_FAILED")
    if outcome.cancelled or cancel_event.is_set():
        return ToolStageOutcome(
            cancelled=True,
            context_text=confirmation.context_text,
            pending_operation_update=confirmation.pending_operation_update,
            order_refs=confirmation.order_refs,
            focus_updates=confirmation.focus_updates,
        )
    if not outcome.outcomes:
        return ToolStageOutcome(
            context_text=confirmation.context_text,
            pending_operation_update=confirmation.pending_operation_update,
            order_refs=confirmation.order_refs,
        )
    effective = (
        source_plan.effective_source
        if source_plan is not None
        else DataSource.LOCAL_SIMULATED
    )
    record = source_plan.focus_record if source_plan is not None else None
    notice = (
        dict(source_plan.notice)
        if source_plan is not None and source_plan.notice is not None
        else None
    )
    # 未产生任务且无需更新状态时，保留原有 railway_source 记录（如无重跑参数的在线重试）。
    if effective is DataSource.ONLINE_JISU:
        failure = build_failure_source_update(agent_context.railway_failures)
        if failure is not None:
            failure_record, failure_notice = failure
            record = failure_record
            notice = merge_source_notices(notice, failure_notice)
    focus_updates = {"railway_source": record} if record is not None else {}
    notice = _finalize_source_notice(notice, record, effective)
    intents = (
        [item.value for item in parse_result.business_intents]
        if isinstance(parse_result, ParseResult)
        else []
    )
    records = build_tool_state_records(outcome.outcomes)
    qa_context = (
        build_knowledge_qa_context(outcome.outcomes, knowledge_resolution)
        if knowledge_resolution is not None
        else None
    )
    knowledge_items = (
        qa_knowledge_items(qa_context, intents=intents)
        if qa_context is not None
        else extract_knowledge_evidence(outcome.outcomes, intents=intents)
    )
    sanitized_outcomes = sanitize_knowledge_outcomes(outcome.outcomes, qa_context)
    tools = {item.task.tool for item in outcome.outcomes}
    pending_update = confirmation.pending_operation_update
    if pending_update is None and context.allow_write_tools:
        pending_update = invalidate_after_plan_change(
            database=database,
            registry=registry,
            conversation_id=context.conversation_id,
            binding_focus=binding.focus,
            completed_tools={
                item.task.tool
                for item in outcome.outcomes
                if item.status == "COMPLETED"
            },
        )
    return ToolStageOutcome(
        context_text=build_tool_context_text(
            sanitized_outcomes, registry, source_notice=notice
        )
        + confirmation.context_text,
        knowledge_items=knowledge_items,
        knowledge_qa=qa_context,
        knowledge_only=qa_context is not None and tools == {"search_railway_knowledge"},
        display_collections=records.display_collections,
        pending_operations=records.pending_operations,
        canvas=records.canvas,
        focus_updates=focus_updates,
        planning_sets=records.planning_sets,
        pending_operation_update=pending_update,
        order_refs=confirmation.order_refs,
        retrieval_snapshot=_retrieval_snapshot_from_outcomes(
            outcome.outcomes, knowledge_resolution
        ),
    )


__all__ = [
    "ToolStageOutcome",
    "build_agent_context",
    "evidence_relevance",
    "execute_tool_stage",
    "extract_knowledge_evidence",
]
