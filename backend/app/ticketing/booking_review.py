"""确认执行前的外部复核：短读事务读取计划/乘客/本地库存并做在线只读复核。"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import ValidationError

from app.core.time import to_utc
from app.database.session import Database
from app.railway.enums import DataSource
from app.ticketing.common import _local_inventory, _unique_legs
from app.ticketing.models import PendingOperationRecord
from app.ticketing.revalidation import (
    OnlineReviewFn,
    OnlineReviewLeg,
    OnlineReviewRequest,
)
from app.ticketing.schemas import BookingQuote
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError


class ConditionsChanged(Exception):
    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


class ConfirmationFailure(Exception):
    def __init__(self, reason_code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message
        self.retryable = retryable


class ConcurrentRace(Exception):
    pass


def review_before_write(
    database: Database,
    operation_id: uuid.UUID,
    now: datetime,
    online_review: OnlineReviewFn | None,
) -> tuple[str, str, str] | None:
    """短读事务完成外部复核；返回 (terminal, code, message) 或 None 表示通过。"""
    online_legs: list[OnlineReviewLeg] = []
    quote: BookingQuote | None = None
    with database.session() as session:
        row = session.get(PendingOperationRecord, operation_id)
        if row is None or row.status != "PENDING":
            return None
        expires_at = to_utc(row.expires_at)
        if now > expires_at:
            return ("EXPIRED", "QUOTE_EXPIRED", "当前购票报价已过期，请重新报价并再次明确确认")
        try:
            quote = BookingQuote.model_validate(row.quote)
        except ValidationError:
            return ("FAILED", "QUOTE_CORRUPT", "购票报价数据损坏，无法执行，请重新报价")
        try:
            plan = trips_service.get_trip(session, quote.plan_id)
        except (TripNotFound, TripValidationError):
            return (
                "INVALIDATED",
                "PLAN_CHANGED",
                "原计划已删除或不可用，请重新规划、报价并再次确认",
            )
        if plan.revision != quote.revision:
            return (
                "INVALIDATED",
                "PLAN_CHANGED",
                f"原计划版本已变化（当前最新 revision 为 {plan.revision}），请重新报价并再次确认",
            )
        plan_passenger_ids = {item.id for item in plan.passengers}
        if any(item.passenger_id not in plan_passenger_ids for item in quote.passengers):
            return ("INVALIDATED", "PASSENGER_CHANGED", "所选乘车人已变化，请重新报价并再次确认")
        passenger_count = len(quote.passengers)
        for leg in _unique_legs(quote.tickets):
            if leg.source is not DataSource.LOCAL_SIMULATED:
                continue
            service, inventory = _local_inventory(session, leg.candidate_id, leg.seat_type.value)
            if service is None or inventory is None:
                return ("INVALIDATED", "DATA_UNAVAILABLE", "本地模拟库存与报价不对应，请重新报价")
            if (
                inventory.price_fen is None
                or inventory.price_fen != leg.price_fen
                or inventory.remaining is None
                or inventory.remaining < passenger_count
            ):
                return (
                    "INVALIDATED",
                    "PRICE_OR_INVENTORY_CHANGED",
                    "本地模拟票价或余量已变化，请重新报价并再次确认",
                )
        for leg in _unique_legs(quote.tickets):
            if leg.source is DataSource.ONLINE_JISU:
                online_legs.append(
                    OnlineReviewLeg(
                        candidate_id=leg.candidate_id,
                        seat_type=leg.seat_type,
                        train_number=leg.train_number,
                        origin_station_name=leg.origin_station.name,
                        destination_station_name=leg.destination_station.name,
                        departure_at=leg.departure_at,
                        expected_price_fen=leg.price_fen,
                    )
                )
        if online_legs and online_review is None:
            return (
                "INVALIDATED",
                "ONLINE_RECHECK_UNAVAILABLE",
                "在线来源报价需要只读复核，但当前无法复核，请重新查询并报价",
            )
    assert quote is not None
    if online_legs:
        assert online_review is not None
        review = online_review(
            OnlineReviewRequest(
                operation_id=operation_id,
                passenger_count=len(quote.passengers),
                legs=tuple(online_legs),
            )
        )
        if not review.ok:
            return (
                "INVALIDATED",
                review.reason_code or "ONLINE_RECHECK_FAILED",
                review.message,
            )
    return None


__all__ = [
    "ConditionsChanged",
    "ConfirmationFailure",
    "ConcurrentRace",
    "review_before_write",
]
