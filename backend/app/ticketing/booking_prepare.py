"""购票报价准备：校验计划版本、结果集归属、乘车人、票价与余量并写待确认操作。"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.time import to_utc
from app.planning.enums import OptionVerdict
from app.planning.result_sets import PlanningResultSet, result_set_collection
from app.planning.schemas import OptionEvaluation
from app.railway.enums import AvailabilityStatus, DataSource
from app.ticketing.common import QUOTE_TTL, _local_inventory
from app.ticketing.errors import (
    BookingNotFoundError,
    BookingRevisionConflict,
    InvalidPassengerError,
    QuoteConditionError,
    ResultSetError,
    TicketValidationError,
)
from app.ticketing.models import PendingOperationRecord
from app.ticketing.schemas import (
    BookingImpact,
    BookingQuote,
    InventoryDeduction,
    PendingResult,
    PrepareBookingInput,
    QuoteData,
    QuotePassenger,
    QuoteTicket,
    TicketDraft,
)
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError


def _find_option(
    snapshot: PlanningResultSet, option_id: uuid.UUID
) -> OptionEvaluation | None:
    planning = snapshot.planning_result
    if planning.recommendation is not None:
        for row in planning.recommendation.recommended:
            if row.option_id == option_id:
                return row.evaluation
    for evaluation in planning.feasible:
        if evaluation.option.option_id == option_id:
            return evaluation
    return None


def _resolve_option(
    planning_sets: Sequence[PlanningResultSet],
    *,
    plan_id: uuid.UUID,
    revision: int,
    option_id: uuid.UUID,
    now: datetime,
) -> tuple[PlanningResultSet, OptionEvaluation]:
    matching: list[tuple[PlanningResultSet, OptionEvaluation]] = []
    for snapshot in result_set_collection(planning_sets):
        if snapshot.plan_id != plan_id or snapshot.revision != revision:
            continue
        evaluation = _find_option(snapshot, option_id)
        if evaluation is not None:
            matching.append((snapshot, evaluation))
    if not matching:
        raise ResultSetError(
            "RESULT_SET_NOT_FOUND",
            "当前计划的方案结果集缺失或不包含所选方案，请重新查询方案后再购票",
        )
    fresh = [
        pair
        for pair in matching
        if now <= to_utc(pair[0].expires_at)
    ]
    if not fresh:
        raise ResultSetError(
            "RESULT_SET_EXPIRED", "当前方案结果已过期，请重新查询并确认方案后再购票"
        )
    fresh.sort(key=lambda pair: to_utc(pair[0].queried_at))
    snapshot, evaluation = fresh[-1]
    if (
        evaluation.verdict is not OptionVerdict.FEASIBLE
        or evaluation.conflicts
        or evaluation.pending
    ):
        raise ResultSetError(
            "DATA_UNAVAILABLE", "所选方案存在待核实或不可用条件，不能生成购票报价"
        )
    return snapshot, evaluation


def _selected_segments(
    option_segments: list[Any], plan_positions: list[int], requested: list[int] | None
) -> tuple[list[Any], list[int]]:
    if requested is None:
        return option_segments, plan_positions
    if any(position not in plan_positions for position in requested):
        raise TicketValidationError(
            "所选行程段不属于当前计划", "INVALID_SEGMENTS"
        )
    chosen = set(requested)
    return (
        [item for item in option_segments if item.segment_position in chosen],
        sorted(chosen),
    )


def prepare_booking(
    session: Session,
    request: PrepareBookingInput,
    *,
    conversation_id: uuid.UUID,
    planning_sets: Sequence[PlanningResultSet],
    now: datetime,
) -> QuoteData:
    now_utc = to_utc(now)
    try:
        plan = trips_service.get_trip(session, request.trip_id)
    except TripNotFound as error:
        raise BookingNotFoundError() from error
    except TripValidationError as error:
        raise TicketValidationError("行程计划数据无效，无法生成购票报价", "TRIP_INVALID") from error
    if plan.revision != request.revision:
        raise BookingRevisionConflict(request.revision, plan.revision)
    passenger_map = {item.id: item for item in plan.passengers}
    if any(pid not in passenger_map for pid in request.passenger_ids):
        raise InvalidPassengerError("所选乘车人不属于当前计划或乘车人无效")
    selected = [
        QuotePassenger(
            passenger_id=pid,
            display_name=passenger_map[pid].display_name,
            position=passenger_map[pid].position,
        )
        for pid in request.passenger_ids
    ]
    snapshot, evaluation = _resolve_option(
        planning_sets,
        plan_id=plan.id,
        revision=request.revision,
        option_id=request.option_id,
        now=now_utc,
    )
    option_segments = sorted(
        evaluation.option.segments, key=lambda item: item.segment_position
    )
    expected_positions = sorted(segment.position for segment in plan.segments)
    if [item.segment_position for item in option_segments] != expected_positions:
        raise ResultSetError(
            "DATA_UNAVAILABLE", "所选方案区间与当前计划不一致，请重新查询方案"
        )
    option_segments, selected_positions = _selected_segments(
        option_segments, expected_positions, request.segment_positions
    )
    passenger_count = len(selected)
    tickets: list[TicketDraft] = []
    deductions: list[InventoryDeduction] = []
    sources: list[DataSource] = []
    for option_segment in option_segments:
        legs = sorted(option_segment.legs, key=lambda item: item.position)
        if (
            not 1 <= len(legs) <= 2
            or [leg.position for leg in legs] != list(range(1, len(legs) + 1))
        ):
            raise ResultSetError("DATA_UNAVAILABLE", "方案乘车区间数据不完整，请重新查询方案")
        for leg in legs:
            service_snapshot = leg.service_snapshot
            if leg.price_fen is None or leg.price_fen < 0:
                raise QuoteConditionError(
                    "PRICE_UNAVAILABLE", "票价未知，无法生成购票报价，请重新查询"
                )
            if (
                service_snapshot.remaining is None
                or service_snapshot.availability is AvailabilityStatus.UNKNOWN
            ):
                raise QuoteConditionError(
                    "REMAINING_UNKNOWN", "余量未知，不能按此方案购票，请重新查询"
                )
            if (
                service_snapshot.remaining < passenger_count
                or service_snapshot.availability is AvailabilityStatus.INSUFFICIENT
            ):
                raise QuoteConditionError(
                    "INVENTORY_INSUFFICIENT",
                    f"余量不足：需要 {passenger_count} 张，当前方案区间标注余量 "
                    f"{service_snapshot.remaining}",
                )
            if leg.source is DataSource.LOCAL_SIMULATED:
                service, inventory = _local_inventory(
                    session, service_snapshot.candidate_id, leg.seat_type.value
                )
                if service is None or inventory is None:
                    raise QuoteConditionError(
                        "DATA_UNAVAILABLE", "本地模拟库存与方案区间不对应，请重新查询方案"
                    )
                if (
                    inventory.price_fen is None
                    or leg.price_fen is None
                    or inventory.price_fen != leg.price_fen
                ):
                    raise QuoteConditionError(
                        "DATA_UNAVAILABLE", "本地模拟票价与方案不一致，请重新查询方案"
                    )
                if inventory.remaining is None:
                    raise QuoteConditionError(
                        "REMAINING_UNKNOWN", "本地模拟余量未知，不能按此方案购票"
                    )
                if inventory.remaining < passenger_count:
                    raise QuoteConditionError(
                        "INVENTORY_INSUFFICIENT",
                        f"余量不足：需要 {passenger_count} 张，当前余量 {inventory.remaining}",
                    )
                deductions.append(
                    InventoryDeduction(
                        service_id=service.id,
                        candidate_id=service_snapshot.candidate_id,
                        seat_type=leg.seat_type,
                        segment_position=option_segment.segment_position,
                        leg_position=leg.position,
                        passenger_count=passenger_count,
                    )
                )
            elif leg.source is DataSource.ONLINE_JISU:
                pass
            else:  # pragma: no cover - 枚举已限制
                raise QuoteConditionError("DATA_UNAVAILABLE", "未知数据来源，无法生成报价")
            sources.append(leg.source)
            for passenger in selected:
                tickets.append(
                    TicketDraft(
                        trip_id=plan.id,
                        trip_title=plan.title,
                        passenger_id=passenger.passenger_id,
                        passenger_name=passenger.display_name,
                        passenger_position=passenger.position,
                        segment_position=option_segment.segment_position,
                        leg_position=leg.position,
                        candidate_id=service_snapshot.candidate_id,
                        train_number=service_snapshot.train_number,
                        train_type=service_snapshot.train_type,
                        origin_station=service_snapshot.origin_station,
                        destination_station=service_snapshot.destination_station,
                        departure_at=service_snapshot.departure_at,
                        arrival_at=service_snapshot.arrival_at,
                        duration_minutes=service_snapshot.duration_minutes,
                        seat_type=leg.seat_type,
                        price_fen=leg.price_fen,
                        source=leg.source,
                        queried_at=service_snapshot.queried_at,
                    )
                )
    total_amount = sum(item.price_fen for item in tickets)
    distinct_sources: list[DataSource] = []
    for source in sources:
        if source not in distinct_sources:
            distinct_sources.append(source)
    leg_count = len(tickets) // passenger_count
    parts = [
        f"将生成 1 笔模拟订单与 {len(tickets)} 张模拟车票"
        f"（{passenger_count} 人 × {leg_count} 个乘车区间），合计 ¥{total_amount / 100:.2f}"
    ]
    if deductions:
        parts.append(f"确认时扣减本地模拟库存（{leg_count} 个区间 × {passenger_count} 张）")
    if DataSource.ONLINE_JISU in distinct_sources:
        parts.append("在线来源仅作只读快照复核，不修改在线库存")
    parts.append("不产生真实支付或真实出票")
    impact = BookingImpact(
        ticket_count=len(tickets),
        passenger_count=passenger_count,
        local_inventory_deductions=deductions,
        online_snapshot_only=DataSource.ONLINE_JISU in distinct_sources,
        modifies_online_inventory=False,
        real_payment=False,
        summary="；".join(parts) + "。",
    )
    expires_at = now_utc + QUOTE_TTL
    quote_model = BookingQuote(
        plan_id=plan.id,
        revision=plan.revision,
        option_id=request.option_id,
        result_set_id=snapshot.result_set_id,
        trip_title=plan.title,
        passengers=selected,
        tickets=tickets,
        total_amount_fen=total_amount,
        sources=distinct_sources,
        impact=impact,
        segment_positions=selected_positions,
    )
    existing = list(
        session.scalars(
            select(PendingOperationRecord).where(
                PendingOperationRecord.conversation_id == conversation_id,
                PendingOperationRecord.status == "PENDING",
            )
        )
    )
    for old in existing:
        old.status = "INVALIDATED"
        old.result = PendingResult(
            operation_id=old.id,
            status="INVALIDATED",
            reason_code="SUPERSEDED",
            message="已被新的购票报价替代，请核对新报价并确认",
            recorded_at=now_utc,
        ).model_dump(mode="json")
    if existing:
        session.flush()
    operation_id = uuid.uuid4()
    row = PendingOperationRecord(
        id=operation_id,
        conversation_id=conversation_id,
        order_id=None,
        type="BOOKING",
        status="PENDING",
        targets=[str(item.passenger_id) for item in selected],
        quote=quote_model.model_dump(mode="json"),
        expected_revision=request.revision,
        created_at=now_utc,
        expires_at=expires_at,
        result=None,
    )
    session.add(row)
    session.flush()
    quote_tickets = [
        QuoteTicket(
            passenger_id=item.passenger_id,
            passenger_name=item.passenger_name,
            segment_position=item.segment_position,
            leg_position=item.leg_position,
            train_number=item.train_number,
            train_type=item.train_type,
            origin_station_name=item.origin_station.name,
            destination_station_name=item.destination_station.name,
            origin_city=item.origin_station.city,
            destination_city=item.destination_station.city,
            departure_at=item.departure_at,
            arrival_at=item.arrival_at,
            seat_type=item.seat_type,
            price_fen=item.price_fen,
            source=item.source,
            candidate_id=item.candidate_id,
        )
        for item in tickets
    ]
    return QuoteData(
        operation_id=operation_id,
        quote_type="BOOKING",
        targets=[item.passenger_id for item in selected],
        fee_fen=total_amount,
        difference_fen=None,
        expires_at=expires_at,
        status="PENDING",
        plan_id=plan.id,
        revision=plan.revision,
        option_id=request.option_id,
        passengers=selected,
        tickets=quote_tickets,
        total_amount_fen=total_amount,
        sources=distinct_sources,
        impact=impact,
        segment_positions=selected_positions,
    )


__all__ = ["prepare_booking"]
