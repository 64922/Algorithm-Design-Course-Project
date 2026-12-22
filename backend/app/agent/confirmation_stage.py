"""确认处理器：在统一标准执行路径内执行待确认购票操作、取消与失效。

确认处理器不注册为模型工具；外部复核先于短写事务；写保护拒绝旧分支重放。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.agent.execution_store import (
    RedactedSummary,
    finish_task_execution,
    start_task_execution,
)
from app.agent.pending_quote import pending_summary_from_snapshot
from app.agent.primitives import parse_uuid
from app.agent.task_graph import TaskDefinition
from app.agent.tool_context import TOOL_CONTEXT_HEADER, _bound
from app.agent.tool_registry import ToolRegistry
from app.conversation.state_models import PendingOperation
from app.core.time import to_utc, utc_now
from app.database.session import Database
from app.nlp.schemas import ParseResult
from app.ticketing import service as ticketing_service
from app.ticketing.schemas import ConfirmationResult

logger = logging.getLogger("railmind")
CONFIRM_TASK_ID = "confirm_pending_operation"
CONFIRM_TOOL = "confirm_pending_operation"
CONFIRM_DISPLAY_TEXT = "确认模拟购票"
REFUND_DISPLAY_TEXT = "确认模拟退票"
CHANGE_DISPLAY_TEXT = "确认模拟改签"
_CONFIRM_GUIDANCE = (
    "以上为服务端确认处理器与受控工具返回的事实数据，仅可作为回答依据，不得据此授权交易；"
    "请如实说明办理结果、订单号、金额、票据数量、退票手续费或失败原因，不得编造订单或伪造办理成功；"
    "过期、失效、失败或写保护拒绝时须说明原因，并提示重新报价与再次明确确认。"
)


@dataclass(frozen=True)
class ConfirmationStageOutcome:
    context_text: str = ""
    cancelled: bool = False
    pending_operation_update: PendingOperation | None = None
    order_refs: tuple[dict[str, Any], ...] = ()
    focus_updates: dict[str, Any] = field(default_factory=dict)
    blocked_plan_context: str = ""
    blocked: bool = False


def _now(registry: ToolRegistry) -> datetime:
    source = registry.clock
    value = source() if callable(source) else utc_now()
    return to_utc(value) if isinstance(value, datetime) else utc_now()


def _quote_summary(snapshot: ticketing_service.PendingSnapshot) -> dict[str, Any]:
    return pending_summary_from_snapshot(snapshot)


def pending_view(snapshot: ticketing_service.PendingSnapshot) -> PendingOperation:
    status = snapshot.status
    if status not in {
        "PENDING",
        "CANCELLED",
        "EXPIRED",
        "CONFIRMED",
        "SUCCEEDED",
        "FAILED",
        "INVALIDATED",
    }:
        status = "FAILED"
    operation_type = (
        snapshot.type if snapshot.type in {"BOOKING", "REFUND", "CHANGE"} else "BOOKING"
    )
    return PendingOperation(
        operation_id=str(snapshot.operation_id),
        operation_type=operation_type,
        status=status,
        targets=list(snapshot.targets),
        quote=_quote_summary(snapshot),
        expected_revision=snapshot.expected_revision,
        expires_at=snapshot.expires_at.isoformat(),
        confirmed=snapshot.status == "SUCCEEDED",
    )


def _context_text(payload: dict[str, Any]) -> str:
    envelope = {
        "source_authorization": "READ_ONLY_LOCAL",
        "authorized": False,
        "guidance": _CONFIRM_GUIDANCE,
        **payload,
    }
    return TOOL_CONTEXT_HEADER + json.dumps(
        _bound(envelope, max_items=8), ensure_ascii=False, separators=(",", ":")
    )


def _display_text(snapshot: ticketing_service.PendingSnapshot) -> str:
    if snapshot.type == "REFUND":
        return REFUND_DISPLAY_TEXT
    if snapshot.type == "CHANGE":
        return CHANGE_DISPLAY_TEXT
    return CONFIRM_DISPLAY_TEXT


def _confirmation_payload(
    result: ConfirmationResult,
    *,
    task_status: str,
    duration_ms: float,
    display_text: str = CONFIRM_DISPLAY_TEXT,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "task_id": CONFIRM_TASK_ID,
        "tool": CONFIRM_TOOL,
        "display_text": display_text,
        "depends_on": [],
        "status": task_status,
        "duration_ms": duration_ms,
        "data": result.model_dump(mode="json"),
    }
    if not result.succeeded:
        entry["error"] = {
            "code": result.reason_code or "CONFIRMATION_FAILED",
            "message": result.message,
            "retryable": result.retryable,
        }
    return {"tasks": [entry]}


def _blocked_text() -> str:
    payload = {
        "authorized": False,
        "plan_rejected": {
            "code": "WRITE_REPLAY_FORBIDDEN",
            "message": "编辑、重新生成或重试不会重放写操作",
        },
        "guidance": (
            "确认处理器属于写操作，当前分支/重试处于写保护，"
            "未执行任何确认或写入；请如实说明未办理。"
        ),
    }
    return TOOL_CONTEXT_HEADER + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _no_pending_text() -> str:
    return _context_text(
        {
            "tasks": [],
            "confirmation": {
                "status": "NO_OPERATION",
                "succeeded": False,
                "message": (
                    "当前会话没有待确认的购票或退票报价，未执行任何操作；"
                    "请先请求报价后再明确确认。"
                ),
            },
        }
    )


async def execute_confirmation_stage(
    *,
    database: Database,
    registry: ToolRegistry,
    run_id: uuid.UUID,
    conversation_id: uuid.UUID,
    parse_result: ParseResult | None,
    binding_focus: dict[str, Any],
    allow_write_tools: bool,
    emit: Any,
    cancel_event: asyncio.Event,
) -> ConfirmationStageOutcome:
    if not isinstance(parse_result, ParseResult) or not parse_result.applied:
        return ConfirmationStageOutcome()
    if parse_result.conflicts:
        return ConfirmationStageOutcome()
    intents = {item.value for item in parse_result.business_intents}
    working = binding_focus.get("working_memory")
    pending_id: uuid.UUID | None = None
    if isinstance(working, dict):
        raw_pending = working.get("pending_operation")
        if isinstance(raw_pending, dict):
            pending_id = parse_uuid(raw_pending.get("operation_id"))
    pure_confirm = intents == {"CONFIRM"} and not parse_result.confirmation_invalidated
    pure_cancel = intents == {"CANCEL"}
    invalidated = parse_result.confirmation_invalidated
    if not pure_confirm and not pure_cancel and not invalidated:
        return ConfirmationStageOutcome()
    if not allow_write_tools:
        if pure_confirm:
            return ConfirmationStageOutcome(blocked=True, blocked_plan_context=_blocked_text())
        return ConfirmationStageOutcome()
    snapshot = ticketing_service.load_pending_snapshot(
        database, conversation_id, pending_id
    )
    if pure_confirm:
        if snapshot is None:
            return ConfirmationStageOutcome(context_text=_no_pending_text())
        if cancel_event.is_set():
            return ConfirmationStageOutcome(cancelled=True)
        display_text = _display_text(snapshot)
        task = TaskDefinition(task_id=CONFIRM_TASK_ID, tool=CONFIRM_TOOL, params={})
        base: dict[str, Any] = {
            "task_id": CONFIRM_TASK_ID,
            "tool": CONFIRM_TOOL,
            "display_text": display_text,
            "depends_on": [],
            "usage": None,
        }
        if not start_task_execution(database, run_id, task, display_text=display_text):
            error = {
                "code": "TOOL_EXECUTION_FAILED",
                "message": "确认任务记录冲突，已拒绝重复执行",
                "retryable": False,
            }
            emit("task.failed", {**base, "duration_ms": 0.0, "error": error})
            return ConfirmationStageOutcome(
                context_text=_context_text(
                    {
                        "tasks": [],
                        "confirmation": {
                            "status": "FAILED",
                            "reason_code": "TOOL_EXECUTION_FAILED",
                            "message": error["message"],
                        },
                    }
                )
            )
        emit("task.started", base)
        started = time.perf_counter()

        def run_confirm() -> ConfirmationResult | None:
            # 取消发生在执行前：不得开始确认事务。
            if cancel_event.is_set():
                return None
            if snapshot.type == "REFUND":
                return ticketing_service.confirm_refund(
                    database, snapshot.operation_id, now=_now(registry)
                )
            if snapshot.type == "CHANGE":
                return ticketing_service.confirm_change(
                    database, snapshot.operation_id,
                    now=_now(registry), clock=lambda: _now(registry),
                )
            # 在线来源仅购票确认需要只读复核；退票/改签仅作本地票据处理。
            return ticketing_service.confirm_booking(
                database,
                snapshot.operation_id,
                now=_now(registry),
                online_review=getattr(registry, "online_review", None),
            )

        try:
            outcome = await asyncio.to_thread(run_confirm)
            if outcome is None:
                duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
                emit("task.cancelled", {**base, "duration_ms": duration_ms})
                finish_task_execution(
                    database,
                    run_id,
                    CONFIRM_TASK_ID,
                    RedactedSummary(
                        status="CANCELLED",
                        duration_ms=duration_ms,
                        display_text=display_text,
                    ),
                )
                return ConfirmationStageOutcome(cancelled=True)
            result = outcome
        except Exception as error:
            logger.warning(
                "确认处理器执行异常 run_id=%s operation_id=%s error=%s",
                run_id,
                snapshot.operation_id,
                type(error).__name__,
            )
            verified: ConfirmationResult | None = None
            try:
                verified = ticketing_service.lookup_confirmation(
                    database, snapshot.operation_id, now=_now(registry)
                )
            except Exception as lookup_error:
                logger.warning(
                    "确认结果核对失败 operation_id=%s error=%s",
                    snapshot.operation_id,
                    type(lookup_error).__name__,
                )
            if verified is not None and verified.succeeded:
                result = verified
            elif verified is not None and verified.status not in {"PENDING", "SUCCEEDED"}:
                result = verified
            else:
                action_label = (
                    "退票"
                    if snapshot.type == "REFUND"
                    else "改签"
                    if snapshot.type == "CHANGE"
                    else "购票"
                )
                result = ConfirmationResult(
                    operation_id=snapshot.operation_id,
                    status="FAILED",
                    succeeded=False,
                    reason_code="CONFIRMATION_FAILED",
                    message=(
                        f"模拟{action_label}确认处理异常，尚未核实办理结果；"
                        "请按操作 ID 或订单列表核对实际状态"
                    ),
                    retryable=True,
                )
        duration_ms = round((time.perf_counter() - started) * 1000.0, 3)
        updated_snapshot = ticketing_service.load_pending_snapshot(
            database, conversation_id, snapshot.operation_id
        )
        pending_update = pending_view(updated_snapshot) if updated_snapshot is not None else None
        order_refs: tuple[dict[str, Any], ...] = ()
        if result.succeeded and result.order is not None:
            emit("task.completed", {**base, "duration_ms": duration_ms})
            finish_task_execution(
                database,
                run_id,
                CONFIRM_TASK_ID,
                RedactedSummary(
                    status="COMPLETED",
                    duration_ms=duration_ms,
                    result_status="SUCCESS",
                    item_count=len(result.order.tickets),
                    display_text=display_text,
                ),
            )
            order_refs = ({"kind": "order", "id": str(result.order.order_id)},)
        else:
            failure_error = {
                "code": result.reason_code or "CONFIRMATION_FAILED",
                "message": result.message,
                "retryable": result.retryable,
            }
            emit(
                "task.failed",
                {**base, "duration_ms": duration_ms, "error": failure_error},
            )
            finish_task_execution(
                database,
                run_id,
                CONFIRM_TASK_ID,
                RedactedSummary(
                    status="FAILED",
                    duration_ms=duration_ms,
                    result_status=result.status,
                    error_code=result.reason_code or "CONFIRMATION_FAILED",
                    display_text=display_text,
                ),
            )
        return ConfirmationStageOutcome(
            context_text=_context_text(
                _confirmation_payload(
                    result,
                    task_status="COMPLETED" if result.succeeded else "FAILED",
                    duration_ms=duration_ms,
                    display_text=display_text,
                )
            ),
            pending_operation_update=pending_update,
            order_refs=order_refs,
        )
    if pure_cancel:
        if snapshot is None or snapshot.status != "PENDING":
            return ConfirmationStageOutcome()
        paused = any(
            cue in parse_result.raw_text for cue in ("等等", "暂停", "先不", "别办")
        )
        if snapshot.type == "REFUND":
            message = (
                "已暂停并取消当前待确认退票操作，未变更票据或库存；如需退票请重新报价并明确确认"
                if paused
                else "已取消当前待确认退票操作，未变更票据或库存"
            )
        elif snapshot.type == "CHANGE":
            message = (
                "已暂停并取消当前待确认改签操作，未变更票据或库存；如需改签请重新报价并明确确认"
                if paused
                else "已取消当前待确认改签操作，未变更票据或库存"
            )
        else:
            message = (
                "已暂停并取消当前待确认操作，未扣减库存或生成订单；如需购票请重新报价并明确确认"
                if paused
                else "已取消当前待确认操作，未扣减库存或生成订单"
            )
        updated = ticketing_service.mark_pending_terminal(
            database,
            conversation_id,
            snapshot.operation_id,
            status="CANCELLED",
            reason_code="USER_CANCELLED",
            message=message,
            now=_now(registry),
        )
        return ConfirmationStageOutcome(
            pending_operation_update=pending_view(updated) if updated is not None else None
        )
    # confirmation_invalidated：带修改的确认不得执行原待办，置 INVALIDATED。
    if snapshot is None or snapshot.status != "PENDING":
        return ConfirmationStageOutcome()
    updated = ticketing_service.mark_pending_terminal(
        database,
        conversation_id,
        snapshot.operation_id,
        status="INVALIDATED",
        reason_code="CONFIRMATION_MODIFIED",
        message="确认内容包含修改，原报价已失效且未执行；请重新核对报价并再次明确确认",
        now=_now(registry),
    )
    return ConfirmationStageOutcome(
        pending_operation_update=pending_view(updated) if updated is not None else None
    )


def invalidate_after_plan_change(
    *,
    database: Database,
    registry: ToolRegistry,
    conversation_id: uuid.UUID,
    binding_focus: dict[str, Any],
    completed_tools: set[str],
) -> PendingOperation | None:
    if not completed_tools & {"modify_trip", "plan_trip"}:
        return None
    working = binding_focus.get("working_memory")
    pending_id: uuid.UUID | None = None
    if isinstance(working, dict):
        raw_pending = working.get("pending_operation")
        if isinstance(raw_pending, dict):
            pending_id = parse_uuid(raw_pending.get("operation_id"))
    snapshot = ticketing_service.load_pending_snapshot(
        database, conversation_id, pending_id
    )
    if snapshot is None or snapshot.status != "PENDING":
        return None
    if snapshot.type != "BOOKING":
        # 退票/改签依据票据快照、替代车次与已核验规则，不随原计划修改/删除失效。
        return None
    updated = ticketing_service.mark_pending_terminal(
        database,
        conversation_id,
        snapshot.operation_id,
        status="INVALIDATED",
        reason_code="PLAN_CHANGED",
        message="计划已变更，原购票报价已失效，请重新报价并再次明确确认",
        now=_now(registry),
    )
    return pending_view(updated) if updated is not None else None


__all__ = [
    "CHANGE_DISPLAY_TEXT",
    "CONFIRM_TOOL",
    "ConfirmationStageOutcome",
    "execute_confirmation_stage",
    "invalidate_after_plan_change",
    "pending_view",
    "REFUND_DISPLAY_TEXT",
]
