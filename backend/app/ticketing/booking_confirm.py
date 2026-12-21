"""确认执行、短写事务、幂等结果与按操作 ID 核对。"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, cast

from pydantic import ValidationError
from sqlalchemy import CursorResult, update

from app.core.time import to_utc
from app.database.session import Database
from app.railway.enums import DataSource
from app.railway.models import SimulatedInventory
from app.ticketing.booking_review import (
    ConcurrentRace,
    ConditionsChanged,
    ConfirmationFailure,
    review_before_write,
)
from app.ticketing.common import (
    TerminalStatus,
    _local_inventory,
    _order_number,
    _unique_legs,
)
from app.ticketing.models import Order, OrderEvent, PendingOperationRecord, Ticket
from app.ticketing.orders import get_order_details
from app.ticketing.revalidation import OnlineReviewFn
from app.ticketing.schemas import (
    BookingQuote,
    ConfirmationResult,
    GetOrderDetailsData,
    PendingResult,
    TicketSnapshot,
)
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError

logger = logging.getLogger("railmind")


def _parse_result(row: PendingOperationRecord) -> PendingResult | None:
    if not isinstance(row.result, dict):
        return None
    try:
        return PendingResult.model_validate(row.result)
    except ValidationError:
        return None


def _order_detail(database: Database, order_id: uuid.UUID) -> GetOrderDetailsData | None:
    with database.session() as session:
        return get_order_details(session, order_id)


def _success_result(
    database: Database,
    operation_id: uuid.UUID,
    row: PendingOperationRecord,
    *,
    already: bool,
) -> ConfirmationResult:
    payload = _parse_result(row)
    order: GetOrderDetailsData | None = None
    if payload is not None and payload.order_id is not None:
        order = _order_detail(database, payload.order_id)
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


def _non_pending_result(row: PendingOperationRecord) -> ConfirmationResult:
    payload = _parse_result(row)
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


def _mark_terminal(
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


def _terminal_outcome(
    database: Database,
    operation_id: uuid.UUID,
    target: TerminalStatus,
    *,
    reason_code: str,
    message: str,
    now: datetime,
    retryable: bool,
) -> ConfirmationResult:
    marked = _mark_terminal(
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
            return _success_result(database, operation_id, row, already=True)
        return _non_pending_result(row)

def _execute_short_transaction(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
) -> ConfirmationResult | uuid.UUID:
    """单次短写事务；成功返回订单 ID，失败抛出领域异常并整体回滚。"""
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            raise ConcurrentRace()
        if now > to_utc(row.expires_at):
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
                        message="当前购票报价已过期，请重新报价并再次明确确认",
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
                message="当前购票报价已过期，请重新报价并再次明确确认",
                retryable=True,
            )
        try:
            quote = BookingQuote.model_validate(row.quote)
        except ValidationError as error:
            raise ConfirmationFailure("QUOTE_CORRUPT", "购票报价数据损坏，无法执行") from error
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
            plan = trips_service.get_trip(session, quote.plan_id)
        except (TripNotFound, TripValidationError) as error:
            raise ConditionsChanged("PLAN_CHANGED", "原计划已变化或删除，请重新报价") from error
        if plan.revision != quote.revision:
            raise ConditionsChanged(
                "PLAN_CHANGED", "原计划版本已变化，请重新报价并再次确认"
            )
        passenger_map = {item.id: item for item in plan.passengers}
        if any(item.passenger_id not in passenger_map for item in quote.passengers):
            raise ConditionsChanged("PASSENGER_CHANGED", "所选乘车人已变化，请重新报价")
        passenger_count = len(quote.passengers)
        unique_legs = _unique_legs(quote.tickets)
        for leg in unique_legs:
            if leg.source is not DataSource.LOCAL_SIMULATED:
                continue
            _, inventory = _local_inventory(session, leg.candidate_id, leg.seat_type.value)
            if (
                inventory is None
                or inventory.price_fen is None
                or inventory.price_fen != leg.price_fen
                or inventory.remaining is None
                or inventory.remaining < passenger_count
            ):
                raise ConditionsChanged(
                    "PRICE_OR_INVENTORY_CHANGED", "本地模拟票价或余量已变化，请重新报价"
                )
        order_id = uuid.uuid4()
        order_number = _order_number(operation_id)
        order = Order(
            id=order_id,
            trip_id=plan.id,
            order_number=order_number,
            created_at=now,
        )
        session.add(order)
        session.flush()
        ticket_ids: list[uuid.UUID] = []
        for draft in quote.tickets:
            passenger = passenger_map[draft.passenger_id]
            snapshot = TicketSnapshot(
                trip_id=plan.id,
                trip_title=plan.title,
                passenger_id=passenger.id,
                passenger_name=passenger.display_name,
                passenger_position=passenger.position,
                segment_position=draft.segment_position,
                leg_position=draft.leg_position,
                candidate_id=draft.candidate_id,
                train_number=draft.train_number,
                train_type=draft.train_type,
                origin_station=draft.origin_station,
                destination_station=draft.destination_station,
                departure_at=draft.departure_at,
                arrival_at=draft.arrival_at,
                duration_minutes=draft.duration_minutes,
                seat_type=draft.seat_type,
                price_fen=draft.price_fen,
                source=draft.source,
                queried_at=draft.queried_at,
                issued_at=now,
            )
            ticket_id = uuid.uuid4()
            session.add(
                Ticket(
                    id=ticket_id,
                    order_id=order_id,
                    passenger_id=passenger.id,
                    replaces_ticket_id=None,
                    status="ISSUED",
                    snapshot=snapshot.model_dump(mode="json"),
                    price_fen=draft.price_fen,
                    issued_at=now,
                )
            )
            ticket_ids.append(ticket_id)
        session.flush()
        for leg in unique_legs:
            if leg.source is not DataSource.LOCAL_SIMULATED:
                continue
            result = session.execute(
                update(SimulatedInventory)
                .where(
                    SimulatedInventory.service_id == leg.candidate_id,
                    SimulatedInventory.seat_type == leg.seat_type.value,
                    SimulatedInventory.remaining.is_not(None),
                    SimulatedInventory.remaining >= passenger_count,
                )
                .values(remaining=SimulatedInventory.remaining - passenger_count)
                .execution_options(synchronize_session=False)
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise ConditionsChanged(
                    "PRICE_OR_INVENTORY_CHANGED", "本地模拟库存余量不足，请重新报价"
                )
        message = (
            f"模拟购票成功：订单 {order_number}，共 {len(ticket_ids)} 张模拟车票，"
            f"合计 ¥{quote.total_amount_fen / 100:.2f}。未产生真实支付或真实出票。"
        )
        session.add(
            OrderEvent(
                id=uuid.uuid4(),
                order_id=order_id,
                operation_id=operation_id,
                event_type="BOOKING_ISSUED",
                ticket_ids=[str(item) for item in ticket_ids],
                amount_fen=quote.total_amount_fen,
                created_at=now,
            )
        )
        row = session.get(PendingOperationRecord, operation_id)
        if row is None:
            raise ConfirmationFailure("OPERATION_NOT_FOUND", "待确认操作不存在")
        row.status = "SUCCEEDED"
        row.order_id = order_id
        row.result = PendingResult(
            operation_id=operation_id,
            status="SUCCEEDED",
            order_id=order_id,
            order_number=order_number,
            ticket_count=len(ticket_ids),
            total_amount_fen=quote.total_amount_fen,
            reason_code=None,
            message=message,
            recorded_at=now,
        ).model_dump(mode="json")
        return order_id


def confirm_booking(
    database: Database,
    operation_id: uuid.UUID,
    *,
    now: datetime,
    online_review: OnlineReviewFn | None = None,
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
        if row.status == "SUCCEEDED":
            return _success_result(database, operation_id, row, already=True)
        if row.status != "PENDING":
            return _non_pending_result(row)
    blocked = review_before_write(database, operation_id, now_utc, online_review)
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
    try:
        outcome = _execute_short_transaction(database, operation_id, now_utc)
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
            "模拟购票确认处理异常 operation_id=%s error=%s",
            operation_id,
            type(error).__name__,
        )
        # 短事务异常已由会话上下文回滚；先核实实际状态，再条件记录终态，不臆断回滚结果。
        with database.session() as session:
            existing = session.get(PendingOperationRecord, operation_id)
        if existing is not None and existing.status == "SUCCEEDED":
            return _success_result(database, operation_id, existing, already=True)
        return _terminal_outcome(
            database,
            operation_id,
            "FAILED",
            reason_code="CONFIRMATION_FAILED",
            message="模拟购票执行失败，未确认生成订单；请按操作 ID 或订单列表核对实际状态",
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


def lookup_confirmation(
    database: Database, operation_id: uuid.UUID
) -> ConfirmationResult | None:
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None:
            return None
        if row.status == "SUCCEEDED":
            return _success_result(database, operation_id, row, already=True)
        return _non_pending_result(row)


__all__ = ["confirm_booking", "lookup_confirmation"]
