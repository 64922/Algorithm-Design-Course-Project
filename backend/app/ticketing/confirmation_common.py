"""购票/退票确认执行共用辅助：幂等结果、非待办视图与条件终态写入。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import CursorResult, update

from app.core.time import to_utc
from app.database.session import Database
from app.ticketing.common import TerminalStatus
from app.ticketing.models import PendingOperationRecord
from app.ticketing.orders import get_order_details
from app.ticketing.schemas import (
    ConfirmationResult,
    GetOrderDetailsData,
    PendingResult,
)


def targets_match(raw_targets: Any, expected_ids: list[uuid.UUID]) -> bool:
    """校验待办 targets 为字符串 UUID 列表，且与预期目标票集顺序一致、无重复。"""

    if not isinstance(raw_targets, list) or len(raw_targets) != len(expected_ids):
        return False
    parsed: list[uuid.UUID] = []
    for item in raw_targets:
        if not isinstance(item, str):
            return False
        try:
            parsed.append(uuid.UUID(item))
        except ValueError:
            return False
    return parsed == expected_ids and len(set(parsed)) == len(parsed)


def parse_result(row: PendingOperationRecord) -> PendingResult | None:
    if not isinstance(row.result, dict):
        return None
    try:
        return PendingResult.model_validate(row.result)
    except ValidationError:
        return None


def order_detail(
    database: Database, order_id: uuid.UUID, *, now: datetime | None
) -> GetOrderDetailsData | None:
    with database.session() as session:
        return get_order_details(session, order_id, now=now)


def success_result(
    database: Database,
    operation_id: uuid.UUID,
    row: PendingOperationRecord,
    *,
    already: bool,
    now: datetime | None,
) -> ConfirmationResult:
    payload = parse_result(row)
    order: GetOrderDetailsData | None = None
    if payload is not None and payload.order_id is not None:
        order = order_detail(database, payload.order_id, now=now)
    message = (
        payload.message
        if payload is not None
        else "该操作已办理成功，请通过订单查询核对结果"
    )
    if payload is None or payload.order_id is None or order is None:
        return ConfirmationResult(
            operation_id=operation_id,
            status="SUCCEEDED",
            succeeded=False,
            already_succeeded=already,
            order=None,
            reason_code="RESULT_CORRUPT",
            message="操作结果记录不一致，请通过订单查询核对，不会重复办理",
        )
    return ConfirmationResult(
        operation_id=operation_id,
        status="SUCCEEDED",
        succeeded=True,
        already_succeeded=already,
        order=order,
        reason_code=None,
        message=message,
    )


def non_pending_result(row: PendingOperationRecord) -> ConfirmationResult:
    payload = parse_result(row)
    status = row.status
    if status not in {"PENDING", "CONFIRMED", "SUCCEEDED", "FAILED",
                      "CANCELLED", "EXPIRED", "INVALIDATED"}:
        status = "FAILED"
    message = payload.message if payload is not None else f"当前操作状态为 {status}，未执行"
    reason = payload.reason_code if payload is not None else f"STATUS_{status}"
    return ConfirmationResult(
        operation_id=row.id,
        status=status,
        succeeded=False,
        already_succeeded=False,
        order=None,
        reason_code=reason,
        message=message,
        retryable=status == "EXPIRED",
    )


def mark_terminal(
    database: Database,
    operation_id: uuid.UUID,
    target: TerminalStatus,
    *,
    reason_code: str,
    message: str,
    now: datetime,
    allowed_from: tuple[str, ...] = ("PENDING",),
) -> PendingOperationRecord | None:
    payload = PendingResult(
        operation_id=operation_id,
        status=target,
        reason_code=reason_code,
        message=message,
        recorded_at=to_utc(now),
    ).model_dump(mode="json")
    with database.session() as session:
        result = session.execute(
            update(PendingOperationRecord)
            .where(
                PendingOperationRecord.id == operation_id,
                PendingOperationRecord.status.in_(allowed_from),
            )
            .values(status=target, result=payload)
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            return None
        return session.get(PendingOperationRecord, operation_id, populate_existing=True)


def terminal_outcome(
    database: Database,
    operation_id: uuid.UUID,
    target: TerminalStatus,
    *,
    reason_code: str,
    message: str,
    now: datetime,
    retryable: bool,
) -> ConfirmationResult:
    marked = mark_terminal(
        database,
        operation_id,
        target,
        reason_code=reason_code,
        message=message,
        now=now,
    )
    if marked is not None:
        return ConfirmationResult(
            operation_id=operation_id,
            status=target,
            succeeded=False,
            reason_code=reason_code,
            message=message,
            retryable=retryable,
        )
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None:
            return ConfirmationResult(
                operation_id=operation_id,
                status="FAILED",
                succeeded=False,
                reason_code="OPERATION_NOT_FOUND",
                message="待确认操作不存在",
            )
        if row.status == "SUCCEEDED":
            return success_result(database, operation_id, row, already=True, now=now)
        return non_pending_result(row)


__all__ = [
    "mark_terminal",
    "non_pending_result",
    "order_detail",
    "parse_result",
    "success_result",
    "targets_match",
    "terminal_outcome",
]
