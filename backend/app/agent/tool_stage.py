"""标准执行路径中的工具阶段：状态绑定、确定性规划、统一校验与调度、结果上下文。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass

from app.agent.repository import RunContext
from app.agent.state import RunGone
from app.agent.state_stage import ConversationBinding, load_conversation_binding
from app.agent.task_graph import TaskGraphError
from app.agent.tool_context import build_rejected_plan_context, build_tool_context_text
from app.agent.tool_planner import DeterministicToolPlanner, TaskPlanner
from app.agent.tool_registry import AgentContext, ToolRegistry
from app.agent.tool_scheduler import EmitCallback, ToolScheduler
from app.database.session import Database
from app.nlp.schemas import ParseResult

logger = logging.getLogger("railmind")


@dataclass(frozen=True)
class ToolStageOutcome:
    context_text: str = ""
    cancelled: bool = False


def _parse_uuid(value: object) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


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
    for ref in binding.result_refs:
        raw_kind = ref.get("kind")
        if not isinstance(raw_kind, str):
            continue
        kind = kind_map.get(raw_kind.strip().lower())
        if kind is None:
            continue
        parsed = _parse_uuid(ref.get("id"))
        if parsed is not None:
            allowed[kind].add(parsed)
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
        trip_revisions={},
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
    except Exception as error:
        logger.warning(
            "工具规划异常 run_id=%s error=%s", run_id, type(error).__name__
        )
        return ToolStageOutcome(
            context_text=build_rejected_plan_context(
                TaskGraphError("TOOL_PLAN_REJECTED")
            )
        )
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
    except Exception as error:
        logger.warning(
            "工具执行阶段异常 run_id=%s error=%s", run_id, type(error).__name__
        )
        return ToolStageOutcome(
            context_text=build_rejected_plan_context(
                TaskGraphError("TOOL_PLAN_REJECTED")
            )
        )
    if outcome.cancelled or cancel_event.is_set():
        return ToolStageOutcome(cancelled=True)
    if not outcome.outcomes:
        return ToolStageOutcome()
    return ToolStageOutcome(
        context_text=build_tool_context_text(outcome.outcomes, registry)
    )


__all__ = ["ToolStageOutcome", "build_agent_context", "execute_tool_stage"]
