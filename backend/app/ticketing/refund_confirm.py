"""退票确认执行：外部复核先于短写事务、条件退票、返还本地库存、汇总事件与幂等。"""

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
from app.ticketing.common import TerminalStatus
from app.ticketing.confirmation_common import non_pending_result as _non_pending_result
from app.ticketing.confirmation_common import success_result as _success_result
from app.ticketing.confirmation_common import terminal_outcome as _terminal_outcome
from app.ticketing.errors import OrderDataError, QuoteConditionError
from app.ticketing.models import Order, OrderEvent, PendingOperationRecord, Ticket
from app.ticketing.orders import compute_order_status
from app.ticketing.refund_rules import assess_refund_fee, load_verified_refund_rule
from app.ticketing.refund_schemas import (
    InventoryRestoration,
    RefundQuote,
    RefundQuoteTicket,
)
from app.ticketing.refund_support import (
    ResolvedTicket,
    load_ticket_snapshot,
    local_restoration_entries,
    money_text,
    order_status_label,
)
from app.ticketing.schemas import ConfirmationResult, PendingResult

logger = logging.getLogger("railmind")


def _targets_match(raw_targets: Any, quote: RefundQuote) -> bool:
    if not isinstance(raw_targets, list) or len(raw_targets) != len(quote.tickets):
        return False
    parsed: list[uuid.UUID] = []
    for item in raw_targets:
        if not isinstance(item, str):
            return False
        try:
            parsed.append(uuid.UUID(item))
        except ValueError:
            return False
    expected = [item.ticket_id for item in quote.tickets]
    return parsed == expected and len(set(parsed)) == len(parsed)


def _snapshot_matches(row: Ticket, snapshot: Any, quoted: RefundQuoteTicket) -> bool:
    return (
        row.passenger_id == quoted.passenger_id
        and row.price_fen == quoted.price_fen
        and snapshot.price_fen == quoted.price_fen
        and snapshot.passenger_id == quoted.passenger_id
        and snapshot.passenger_name == quoted.passenger_name
        and snapshot.passenger_position == quoted.passenger_position
        and snapshot.segment_position == quoted.segment_position
        and snapshot.leg_position == quoted.leg_position
        and snapshot.candidate_id == quoted.candidate_id
        and snapshot.train_number == quoted.train_number
        and snapshot.train_type == quoted.train_type
        and snapshot.origin_station.name == quoted.origin_station_name
        and snapshot.origin_station.city == quoted.origin_city
        and snapshot.destination_station.name == quoted.destination_station_name
        and snapshot.destination_station.city == quoted.destination_city
        and snapshot.departure_at == quoted.departure_at
        and snapshot.arrival_at == quoted.arrival_at
        and snapshot.seat_type == quoted.seat_type
        and snapshot.source == quoted.source
    )


def _validate_refund_conditions(
    session: Session, quote: RefundQuote, now: datetime
) -> tuple[Order, list[ResolvedTicket], list[InventoryRestoration]]:
    order = session.get(Order, quote.order_id)
    if order is None:
        raise ConditionsChanged("ORDER_CHANGED", "订单不存在或已被删除，无法办理退票")
    ticket_ids = [item.ticket_id for item in quote.tickets]
    rows = {
        row.id: row
        for row in session.scalars(select(Ticket).where(Ticket.id.in_(ticket_ids)))
    }
    if len(rows) != len(ticket_ids):
        raise ConditionsChanged("TICKET_CHANGED", "目标票据已不存在或已变化，请重新报价")
    resolved: list[ResolvedTicket] = []
    for quoted in quote.tickets:
        row = rows[quoted.ticket_id]
        if row.order_id != quote.order_id:
            raise ConditionsChanged("TICKET_CHANGED", "目标票据归属已变化，请重新报价")
        if row.status != "ISSUED":
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED",
                f"目标票据已不是已出票状态（{row.status}），不能办理退票或已办理过退票，"
                "请重新核对订单",
            )
        try:
            snapshot = load_ticket_snapshot(row)
        except OrderDataError as error:
            raise ConditionsChanged(
                "TICKET_CHANGED", "目标票据数据无效或已变化，请重新核对订单"
            ) from error
        if not _snapshot_matches(row, snapshot, quoted):
            raise ConditionsChanged(
                "TICKET_CHANGED", "目标票据信息已变化，请重新报价并再次确认"
            )
        resolved.append(ResolvedTicket(row=row, snapshot=snapshot))
    resolution = load_verified_refund_rule(session, now)
    rule = resolution.rule
    if rule is None:
        raise ConditionsChanged(
            resolution.reason_code or "REFUND_RULE_UNAVAILABLE",
            resolution.message or "退票费率规则当前不可用，请稍后重新报价",
        )
    if rule.version != quote.rule_version:
        raise ConditionsChanged(
            "REFUND_RULE_CHANGED", "退票费率规则版本已变化，请重新报价并再次确认"
        )
    for ticket, quoted in zip(resolved, quote.tickets, strict=True):
        assessed = assess_refund_fee(
            price_fen=ticket.snapshot.price_fen,
            departure_at=ticket.snapshot.departure_at,
            now=now,
            rule=rule,
            replaced=ticket.row.replaces_ticket_id is not None,
        )
        if not assessed.eligible or assessed.fee_fen is None or assessed.refund_amount_fen is None:
            raise ConditionsChanged(
                assessed.reason_code or "REFUND_FEE_CHANGED",
                assessed.message or "退票条件已变化，请重新报价并再次确认",
            )
        if (
            assessed.fee_fen != quoted.fee_fen
            or assessed.refund_amount_fen != quoted.refund_amount_fen
            or assessed.rule_version != quoted.rule_version
        ):
            raise ConditionsChanged(
                "REFUND_FEE_CHANGED",
                "退票时间条件或费率已变化，请重新报价并再次确认",
            )
    try:
        restorations, _online = local_restoration_entries(session, resolved)
    except QuoteConditionError as error:
        raise ConditionsChanged(error.code, error.message) from error
    return order, resolved, restorations


def review_refund_before_write(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
) -> tuple[str, str, str] | None:
    """短读事务外部复核；返回 (terminal, code, message) 或 None 表示通过。"""

    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            return None
        if row.type != "REFUND":
            return ("FAILED", "QUOTE_CORRUPT", "待确认操作类型不是退票报价")
        if now > to_utc(row.expires_at):
            return ("EXPIRED", "QUOTE_EXPIRED", "当前退票报价已过期，请重新报价并再次明确确认")
        try:
            quote = RefundQuote.model_validate(row.quote)
        except ValidationError:
            return ("FAILED", "QUOTE_CORRUPT", "退票报价数据损坏，无法执行，请重新报价")
        if row.order_id is not None and row.order_id != quote.order_id:
            return ("FAILED", "QUOTE_CORRUPT", "退票报价订单归属不一致，无法执行")
        if not _targets_match(row.targets, quote):
            return ("FAILED", "QUOTE_CORRUPT", "退票报价目标票与待办不一致，无法执行")
        try:
            _validate_refund_conditions(session, quote, now)
        except ConditionsChanged as error:
            return ("INVALIDATED", error.reason_code, error.message)
        except ConfirmationFailure as error:
            return ("FAILED", error.reason_code, error.message)
    return None


def _apply_ticket_refunds(
    session: Session, quote: RefundQuote, order: Order
) -> list[str]:
    for quoted in quote.tickets:
        result = session.execute(
            update(Ticket)
            .where(
                Ticket.id == quoted.ticket_id,
                Ticket.order_id == order.id,
                Ticket.status == "ISSUED",
            )
            .values(status="REFUNDED")
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            raise ConditionsChanged(
                "TICKET_STATE_CHANGED", "目标票据状态已变化，不能办理退票"
            )
    return [str(item.ticket_id) for item in quote.tickets]


def _restore_local_inventory(
    session: Session, restorations: list[InventoryRestoration]
) -> None:
    totals: dict[tuple[uuid.UUID, str], int] = {}
    for item in restorations:
        key = (item.service_id, item.seat_type.value)
        totals[key] = totals.get(key, 0) + item.restore_count
    for (service_id, seat_type), count in sorted(
        totals.items(), key=lambda pair: (pair[0][0].hex, pair[0][1])
    ):
        result = session.execute(
            update(SimulatedInventory)
            .where(
                SimulatedInventory.service_id == service_id,
                SimulatedInventory.seat_type == seat_type,
                SimulatedInventory.remaining.is_not(None),
                SimulatedInventory.remaining + count <= SimulatedInventory.capacity,
            )
            .values(remaining=SimulatedInventory.remaining + count)
            .execution_options(synchronize_session=False)
        )
        if cast(CursorResult[Any], result).rowcount != 1:
            raise ConditionsChanged(
                "INVENTORY_RESTORE_UNAVAILABLE",
                "本地模拟库存返还条件不满足，退票未办理，请稍后重试",
            )


def _record_refund_event(
    session: Session,
    *,
    order_id: uuid.UUID,
    operation_id: uuid.UUID,
    ticket_ids: list[str],
    amount_fen: int,
    now: datetime,
) -> None:
    session.add(
        OrderEvent(
            id=uuid.uuid4(),
            order_id=order_id,
            operation_id=operation_id,
            event_type="REFUND_SUCCEEDED",
            ticket_ids=list(ticket_ids),
            amount_fen=amount_fen,
            created_at=now,
        )
    )


def _execute_refund_short_transaction(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
) -> ConfirmationResult | uuid.UUID:
    """单次短写事务；成功返回订单 ID，失败抛出领域异常并整体回滚。"""

    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            raise ConcurrentRace()
        if row.type != "REFUND":
            raise ConfirmationFailure("QUOTE_CORRUPT", "待确认操作类型不是退票报价")
        if now > to_utc(row.expires_at):
            expired_message = "当前退票报价已过期，请重新报价并再次明确确认"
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
            quote = RefundQuote.model_validate(row.quote)
        except ValidationError as error:
            raise ConfirmationFailure("QUOTE_CORRUPT", "退票报价数据损坏，无法执行") from error
        if row.order_id is not None and row.order_id != quote.order_id:
            raise ConfirmationFailure("QUOTE_CORRUPT", "退票报价订单归属不一致，无法执行")
        if not _targets_match(row.targets, quote):
            raise ConfirmationFailure("QUOTE_CORRUPT", "退票报价目标票与待办不一致，无法执行")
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
        try:
            order, _resolved, restorations = _validate_refund_conditions(session, quote, now)
            ticket_ids = _apply_ticket_refunds(session, quote, order)
            _restore_local_inventory(session, restorations)
            rows_status = list(
                session.scalars(select(Ticket.status).where(Ticket.order_id == order.id))
            )
            order_after = compute_order_status([str(status) for status in rows_status])
            _record_refund_event(
                session,
                order_id=order.id,
                operation_id=operation_id,
                ticket_ids=ticket_ids,
                amount_fen=quote.total_refund_fen,
                now=now,
            )
        except QuoteConditionError as error:
            raise ConditionsChanged(error.code, error.message) from error
        message = (
            f"模拟退票成功：订单 {order.order_number}，已退 {len(ticket_ids)} 张模拟车票，"
            f"手续费 {money_text(quote.total_fee_fen)}，应退 {money_text(quote.total_refund_fen)}，"
            f"订单状态：{order_status_label(order_after)}。未产生真实退款。"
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
            ticket_count=len(ticket_ids),
            total_amount_fen=quote.total_refund_fen,
            fee_fen=quote.total_fee_fen,
            rule_version=quote.rule_version,
            reason_code=None,
            message=message,
            recorded_at=now,
        ).model_dump(mode="json")
        return order.id


def confirm_refund(
    database: Database,
    operation_id: uuid.UUID,
    *,
    now: datetime,
) -> ConfirmationResult:
    # 在线来源票据仅作快照，退票不发起在线调用也不写任何库存。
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
        if row.type != "REFUND":
            return ConfirmationResult(
                operation_id=operation_id,
                status="FAILED",
                succeeded=False,
                reason_code="QUOTE_CORRUPT",
                message="待确认操作类型不是退票报价",
            )
        if row.status == "SUCCEEDED":
            return _success_result(database, operation_id, row, already=True)
        if row.status != "PENDING":
            return _non_pending_result(row)
    try:
        blocked = review_refund_before_write(database, operation_id, now_utc)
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
        outcome = _execute_refund_short_transaction(database, operation_id, now_utc)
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
                return _success_result(database, operation_id, row, already=True)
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
            "模拟退票确认处理异常 operation_id=%s error=%s",
            operation_id,
            type(error).__name__,
        )
        with database.session() as session:
            existing = session.get(PendingOperationRecord, operation_id)
        if existing is not None and existing.status == "SUCCEEDED":
            return _success_result(database, operation_id, existing, already=True)
        return _terminal_outcome(
            database,
            operation_id,
            "FAILED",
            reason_code="CONFIRMATION_FAILED",
            message="模拟退票执行失败，未确认退票结果；请按操作 ID 或订单列表核对实际状态",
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
        return _success_result(database, operation_id, row, already=False)


__all__ = ["confirm_refund", "review_refund_before_write"]
