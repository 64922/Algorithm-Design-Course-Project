"""标准执行路径中的工具阶段：状态绑定、确定性规划、统一校验与调度、结果上下文。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from app.agent.primitives import parse_uuid
from app.agent.repository import RunContext
from app.agent.state import RunGone
from app.agent.state_stage import ConversationBinding, load_conversation_binding
from app.agent.task_graph import TaskGraphError
from app.agent.tool_context import build_rejected_plan_context, build_tool_context_text
from app.agent.tool_outcome import TaskExecutionOutcome
from app.agent.tool_planner import DeterministicToolPlanner, TaskPlanner
from app.agent.tool_registry import AgentContext, ToolRegistry
from app.agent.tool_scheduler import EmitCallback, ToolScheduler
from app.conversation.context_builder import KnowledgeEvidence
from app.database.session import Database
from app.nlp.schemas import ParseResult

logger = logging.getLogger("railmind")


@dataclass(frozen=True)
class ToolStageOutcome:
    context_text: str = ""
    cancelled: bool = False
    knowledge_items: tuple[KnowledgeEvidence, ...] = ()


def _extract_knowledge(
    outcomes: Sequence[TaskExecutionOutcome],
) -> tuple[KnowledgeEvidence, ...]:
    items: list[KnowledgeEvidence] = []
    for outcome in outcomes:
        if outcome.task.tool != "search_railway_knowledge":
            continue
        result = outcome.result
        if result is None:
            continue
        payload = result.model_dump(mode="json")
        data = payload.get("data")
        raw_items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(raw_items, list):
            continue
        for index, raw in enumerate(raw_items[:5]):
            if not isinstance(raw, dict):
                continue
            chunk_id = raw.get("chunk_id")
            version = raw.get("version")
            content = raw.get("content")
            if (
                not isinstance(chunk_id, str)
                or not isinstance(version, str)
                or not isinstance(content, str)
            ):
                continue
            citation = " ".join(
                str(part)
                for part in (raw.get("title"), raw.get("section"), raw.get("location"))
                if isinstance(part, str) and part.strip()
            )[:200]
            relevance = round(max(0.0, min(1.0, 1.0 - index * 0.15)), 2)
            items.append(
                KnowledgeEvidence(
                    chunk_id=chunk_id,
                    version=version,
                    content=content[:2000],
                    citation=citation,
                    relevance=relevance,
                    related_intents=["QUERY_POLICY"],
                )
            )
    return tuple(items)


def _rejected(code: str, message: str | None = None) -> ToolStageOutcome:
    return ToolStageOutcome(context_text=build_rejected_plan_context(TaskGraphError(code, message)))


def build_agent_context(
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    binding: ConversationBinding,
) -> AgentContext:
    allowed: dict[str, set[uuid.UUID]] = {
        "trip": set(),
        "order": set(),
        "ticket": set(),
        "candidate": set(),
        "option": set(),
        "passenger": set(),
    }
    kind_map = {
        "trip": "trip",
        "plan": "trip",
        "order": "order",
        "ticket": "ticket",
        "candidate": "candidate",
        "option": "option",
        "passenger": "passenger",
    }
    trip_revisions: dict[uuid.UUID, int] = {}
    conflicting_revisions: set[uuid.UUID] = set()
    for ref in binding.result_refs:
        kind = kind_map.get(ref.kind.strip().lower())
        if kind is None:
            continue
        parsed = parse_uuid(ref.id)
        if parsed is None:
            continue
        allowed[kind].add(parsed)
        if kind == "trip" and ref.revision is not None:
            existing = trip_revisions.get(parsed)
            if parsed in conflicting_revisions or (
                existing is not None and existing != ref.revision
            ):
                conflicting_revisions.add(parsed)
                trip_revisions.pop(parsed, None)
            else:
                trip_revisions[parsed] = ref.revision
    return AgentContext(
        run_id=run_id,
        conversation_id=conversation_id,
        state_revision=binding.revision,
        source_authorization="READ_ONLY_LOCAL",
        confirmation=None,
        allowed_trip_ids=frozenset(allowed["trip"]),
        allowed_order_ids=frozenset(allowed["order"]),
        allowed_ticket_ids=frozenset(allowed["ticket"]),
        allowed_candidate_ids=frozenset(allowed["candidate"]),
        allowed_option_ids=frozenset(allowed["option"]),
        allowed_passenger_ids=frozenset(allowed["passenger"]),
        trip_revisions=trip_revisions,
    )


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
    if parse_result is None:
        return ToolStageOutcome()
    try:
        binding = load_conversation_binding(
            database,
            context.conversation_id,
            fallback_revision=context.state_revision,
        )
        agent_context = build_agent_context(run_id, context.conversation_id, binding)
        resolved_planner: TaskPlanner = planner or DeterministicToolPlanner()
        planned = resolved_planner.plan(parse_result, binding, registry, agent_context)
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
    if not planned.graph.tasks:
        return ToolStageOutcome()
    try:
        outcome = await scheduler.execute(
            run_id,
            planned.graph,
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
        return ToolStageOutcome(cancelled=True)
    if not outcome.outcomes:
        return ToolStageOutcome()
    return ToolStageOutcome(
        context_text=build_tool_context_text(outcome.outcomes, registry),
        knowledge_items=_extract_knowledge(outcome.outcomes),
    )


__all__ = ["ToolStageOutcome", "build_agent_context", "execute_tool_stage"]
