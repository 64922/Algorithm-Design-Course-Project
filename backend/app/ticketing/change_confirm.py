"""改签确认执行：外部复核先于短写事务、旧票 CHANGED、新票关联、库存净额与事件。"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import CursorResult, select, update
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.database.session import Database
from app.railway.models import SimulatedInventory
from app.ticketing.booking_review import (
    ConcurrentRace,
    ConditionsChanged,
    ConfirmationFailure,
)
from app.ticketing.change_conditions import (
    build_new_snapshot,
    validate_change_conditions,
)
from app.ticketing.change_schemas import ChangeQuote
from app.ticketing.change_support import inventory_net_deltas
from app.ticketing.change_view import settlement_text
from app.ticketing.common import TerminalStatus
from app.ticketing.confirmation_common import non_pending_result as _non_pending_result
from app.ticketing.confirmation_common import success_result as _success_result
from app.ticketing.confirmation_common import targets_match
from app.ticketing.confirmation_common import terminal_outcome as _terminal_outcome
from app.ticketing.inventory_schemas import (
    ChangeInventoryDeduction,
    InventoryRestoration,
)
from app.ticketing.models import OrderEvent, PendingOperationRecord, Ticket
from app.ticketing.orders import compute_order_status
from app.ticketing.refund_support import (
    _all_order_ticket_statuses,
    money_text,
    order_status_label,
)
from app.ticketing.schemas import ConfirmationResult, PendingResult

logger = logging.getLogger("railmind")


def review_change_before_write(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
) -> tuple[str, str, str] | None:
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            return None
        if row.type != "CHANGE":
            return ("FAILED", "QUOTE_CORRUPT", "待确认操作类型不是改签报价")
        if now > to_utc(row.expires_at):
            return (
                "EXPIRED",
                "QUOTE_EXPIRED",
                "当前改签报价已过期，请重新报价并再次明确确认",
            )
        try:
            quote = ChangeQuote.model_validate(row.quote)
        except ValidationError:
            return ("FAILED", "QUOTE_CORRUPT", "改签报价数据损坏，无法执行，请重新报价")
        if row.order_id is not None and row.order_id != quote.order_id:
            return ("FAILED", "QUOTE_CORRUPT", "改签报价订单归属不一致，无法执行")
        if not targets_match(row.targets, [item.ticket_id for item in quote.tickets]):
            return ("FAILED", "QUOTE_CORRUPT", "改签报价目标票与待办不一致，无法执行")
        try:
            validate_change_conditions(session, quote, now)
        except ConditionsChanged as error:
            return ("INVALIDATED", error.reason_code, error.message)
    return None


def _apply_old_ticket_changes(session: Session, quote: ChangeQuote) -> None:
    for quoted in quote.tickets:
        result = session.execute(
            update(Ticket)
            .where(
                Ticket.id == quoted.ticket_id,
                Ticket.order_id == quote.order_id,
                Ticket.status == "ISSUED",
                Ticket.replaces_ticket_id.is_(None),
            )
            .values(status="CHANGED")
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED", "目标票据状态已变化，不能办理改签"
            )


def _create_new_tickets(
    session: Session, quote: ChangeQuote, now: datetime
) -> list[str]:
    new_ids: list[str] = []
    for quoted in quote.tickets:
        existing = session.scalar(
            select(Ticket.id).where(Ticket.replaces_ticket_id == quoted.ticket_id)
        )
        if existing is not None:
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED", "目标票据已有替换票，不能重复改签"
            )
        ticket_id = uuid.uuid4()
        snapshot = build_new_snapshot(quoted, now)
        session.add(
            Ticket(
                id=ticket_id,
                order_id=quote.order_id,
                passenger_id=quoted.passenger_id,
                replaces_ticket_id=quoted.ticket_id,
                status="ISSUED",
                snapshot=snapshot.model_dump(mode="json"),
                price_fen=quoted.new_price_fen,
                issued_at=now,
            )
        )
        new_ids.append(str(ticket_id))
    session.flush()
    return new_ids


def _apply_inventory_net(
    session: Session,
    *,
    restorations: list[InventoryRestoration],
    deductions: list[ChangeInventoryDeduction],
) -> None:
    deltas = inventory_net_deltas(restorations, deductions)
    for (service_id, seat_type), delta in sorted(
        deltas.items(), key=lambda pair: (pair[0][0].hex, pair[0][1])
    ):
        result = session.execute(
            update(SimulatedInventory)
            .where(
                SimulatedInventory.service_id == service_id,
                SimulatedInventory.seat_type == seat_type,
                SimulatedInventory.remaining.is_not(None),
                SimulatedInventory.remaining + delta >= 0,
                SimulatedInventory.remaining + delta <= SimulatedInventory.capacity,
            )
            .values(remaining=SimulatedInventory.remaining + delta)
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            raise ConditionsChanged(
                "INVENTORY_INSUFFICIENT" if delta < 0 else "INVENTORY_RESTORE_UNAVAILABLE",
                "本地模拟库存条件已变化，改签未办理，请重新报价",
            )


def _record_change_event(
    session: Session,
    *,
    order_id: uuid.UUID,
    operation_id: uuid.UUID,
    old_ids: list[str],
    new_ids: list[str],
    amount_fen: int,
    now: datetime,
) -> None:
    session.add(
        OrderEvent(
            id=uuid.uuid4(),
            order_id=order_id,
            operation_id=operation_id,
            event_type="CHANGE_SUCCEEDED",
            ticket_ids=list(old_ids) + list(new_ids),
            amount_fen=amount_fen,
            created_at=now,
        )
    )


def _execute_change_short_transaction(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
) -> ConfirmationResult | uuid.UUID:
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            raise ConcurrentRace()
        if row.type != "CHANGE":
            raise ConfirmationFailure("QUOTE_CORRUPT", "待确认操作类型不是改签报价")
        if now > to_utc(row.expires_at):
            expired_message = "当前改签报价已过期，请重新报价并再次明确确认"
            result = session.execute(
                update(PendingOperationRecord)
                .where(
                    PendingOperationRecord.id == operation_id,
                    PendingOperationRecord.status == "PENDING",
                )
                .values(
                    status="EXPIRED",
                    result=PendingResult(
                        operation_id=operation_id,
                        status="EXPIRED",
                        reason_code="QUOTE_EXPIRED",
                        message=expired_message,
                        recorded_at=now,
                    ).model_dump(mode="json"),
                )
                .execution_options(synchronize_session=False)
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise ConcurrentRace()
            return ConfirmationResult(
                operation_id=operation_id,
                status="EXPIRED",
                succeeded=False,
                reason_code="QUOTE_EXPIRED",
                message=expired_message,
                retryable=True,
            )
        try:
            quote = ChangeQuote.model_validate(row.quote)
        except ValidationError as error:
            raise ConfirmationFailure("QUOTE_CORRUPT", "改签报价数据损坏，无法执行") from error
        if row.order_id is not None and row.order_id != quote.order_id:
            raise ConfirmationFailure("QUOTE_CORRUPT", "改签报价订单归属不一致，无法执行")
        if not targets_match(row.targets, [item.ticket_id for item in quote.tickets]):
            raise ConfirmationFailure("QUOTE_CORRUPT", "改签报价目标票与待办不一致，无法执行")
        claim = session.execute(
            update(PendingOperationRecord)
            .where(
                PendingOperationRecord.id == operation_id,
                PendingOperationRecord.status == "PENDING",
                PendingOperationRecord.expires_at >= now,
            )
            .values(status="CONFIRMED")
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], claim).rowcount != 1:
            raise ConcurrentRace()
        order, _resolved, _replacements, restorations, deductions = (
            validate_change_conditions(session, quote, now)
        )
        old_ids = [str(item.ticket_id) for item in quote.tickets]
        _apply_old_ticket_changes(session, quote)
        new_ids = _create_new_tickets(session, quote, now)
        _apply_inventory_net(
            session, restorations=restorations, deductions=deductions
        )
        session.flush()
        statuses = _all_order_ticket_statuses(session, order.id, now)
        order_after = compute_order_status([status for _, status in statuses])
        _record_change_event(
            session,
            order_id=order.id,
            operation_id=operation_id,
            old_ids=old_ids,
            new_ids=new_ids,
            amount_fen=abs(quote.total_settlement_fen),
            now=now,
        )
        fee_breakdown = (
            f"手续费 {money_text(quote.total_fee_fen)}"
            f"（改签手续费 {money_text(quote.total_change_fee_fen)}"
            f" + 差额退票费 {money_text(quote.total_difference_refund_fee_fen)}）"
        )
        rule_text = f"改签费规则版本 {quote.rule_version}"
        if quote.difference_fee_rule_version is not None:
            rule_text += (
                f"，差额退票费规则版本 {quote.difference_fee_rule_version}"
                + (
                    f"（{quote.difference_fee_rule_source}）"
                    if quote.difference_fee_rule_source
                    else ""
                )
            )
        message = (
            f"模拟改签成功：订单 {order.order_number}，已改签 {len(new_ids)} 张模拟车票，"
            f"{fee_breakdown}，价差 "
            f"{money_text(quote.total_price_difference_fen)}，"
            f"结算 {settlement_text(quote.total_settlement_fen)}，"
            f"{rule_text}，"
            f"订单状态：{order_status_label(order_after)}。未产生真实支付。"
        )
        row = session.get(PendingOperationRecord, operation_id, populate_existing=True)
        if row is None:
            raise ConfirmationFailure("OPERATION_NOT_FOUND", "待确认操作不存在")
        row.status = "SUCCEEDED"
        row.order_id = order.id
        row.result = PendingResult(
            operation_id=operation_id,
            status="SUCCEEDED",
            order_id=order.id,
            order_number=order.order_number,
            ticket_count=len(new_ids),
            total_amount_fen=abs(quote.total_settlement_fen),
            fee_fen=quote.total_fee_fen,
            rule_version=quote.rule_version,
            reason_code=None,
            message=message,
            recorded_at=now,
        ).model_dump(mode="json")
        return order.id


def confirm_change(
    database: Database,
    operation_id: uuid.UUID,
    *,
    now: datetime,
) -> ConfirmationResult:
    now_utc = to_utc(now)
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None:
            return ConfirmationResult(
                operation_id=operation_id,
                status="FAILED",
                succeeded=False,
                reason_code="OPERATION_NOT_FOUND",
                message="待确认操作不存在或已清理",
            )
        if row.type != "CHANGE":
            return ConfirmationResult(
                operation_id=operation_id,
                status="FAILED",
                succeeded=False,
                reason_code="QUOTE_CORRUPT",
                message="待确认操作类型不是改签报价",
            )
        if row.status == "SUCCEEDED":
            return _success_result(database, operation_id, row, already=True, now=now_utc)
        if row.status != "PENDING":
            return _non_pending_result(row)
    try:
        blocked = review_change_before_write(database, operation_id, now_utc)
        if blocked is not None:
            target, code, message = blocked
            return _terminal_outcome(
                database,
                operation_id,
                cast(TerminalStatus, target),
                reason_code=code,
                message=message,
                now=now_utc,
                retryable=target != "FAILED",
            )
        outcome = _execute_change_short_transaction(database, operation_id, now_utc)
    except ConcurrentRace:
        with database.session() as session:
            row = session.get(PendingOperationRecord, operation_id)
            if row is None:
                return ConfirmationResult(
                    operation_id=operation_id,
                    status="FAILED",
                    succeeded=False,
                    reason_code="OPERATION_NOT_FOUND",
                    message="待确认操作不存在或已清理",
                )
            if row.status == "SUCCEEDED":
                return _success_result(database, operation_id, row, already=True, now=now_utc)
            if row.status == "PENDING":
                return ConfirmationResult(
                    operation_id=operation_id,
                    status="PENDING",
                    succeeded=False,
                    reason_code="CONFIRMATION_BUSY",
                    message="当前操作正在处理中，请稍后重试或按操作 ID 核对结果",
                    retryable=True,
                )
            return _non_pending_result(row)
    except ConditionsChanged as error:
        return _terminal_outcome(
            database,
            operation_id,
            "INVALIDATED",
            reason_code=error.reason_code,
            message=error.message,
            now=now_utc,
            retryable=True,
        )
    except ConfirmationFailure as error:
        return _terminal_outcome(
            database,
            operation_id,
            "FAILED",
            reason_code=error.reason_code,
            message=error.message,
            now=now_utc,
            retryable=error.retryable,
        )
    except Exception as error:
        logger.warning(
            "模拟改签确认处理异常 operation_id=%s error=%s",
            operation_id,
            type(error).__name__,
        )
        with database.session() as session:
            existing = session.get(PendingOperationRecord, operation_id)
        if existing is not None and existing.status == "SUCCEEDED":
            return _success_result(database, operation_id, existing, already=True, now=now_utc)
        return _terminal_outcome(
            database,
            operation_id,
            "FAILED",
            reason_code="CONFIRMATION_FAILED",
            message="模拟改签执行失败，未确认改签结果；请按操作 ID 或订单列表核对实际状态",
            now=now_utc,
            retryable=True,
        )
    if isinstance(outcome, ConfirmationResult):
        return outcome
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None:
            return ConfirmationResult(
                operation_id=operation_id,
                status="FAILED",
                succeeded=False,
                reason_code="OPERATION_NOT_FOUND",
                message="待确认操作不存在或已清理",
            )
        return _success_result(database, operation_id, row, already=False, now=now_utc)


__all__ = ["confirm_change", "review_change_before_write"]
