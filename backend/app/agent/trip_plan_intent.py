"""???????? ParseResult ????????? plan_trip/modify_trip ???"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from pydantic import ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import ModifyTripInput, PlanTripInput
from app.agent.trip_plan_fields import (
    _active_plan_ref,
    _budget_mapping,
    _budget_spec,
    _canvas_dates,
    _combine,
    _local_session_date,
    _location_from_value,
    _parse_day,
    _parse_time_window,
    _passengers,
    _relative_shift_change,
    _seat_types,
    _session_utc,
    _stay_extension_change,
    _string_list,
    _train_types,
)
from app.nlp.schemas import ParseResult
from app.planning.modification_schemas import PlanChanges
from app.railway.enums import LocationKind, SeatType
from app.trips.enums import TripStatus, TripType
from app.trips.schemas import (
    PlanConstraints,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripPlan,
)


def build_plan_trip_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    context: AgentContext,
) -> TaskDefinition | None:
    origin = _location_from_value(fields.get("origin"))
    destination = _location_from_value(fields.get("destination"))
    departure_date = _parse_day(fields.get("departure_date"))
    if origin is None or destination is None or departure_date is None:
        return None
    if origin.kind is destination.kind and origin.city == destination.city:
        if origin.kind is LocationKind.CITY or origin.station_code == destination.station_code:
            return None
    requested_return = _parse_day(fields.get("return_date"))
    raw_text = parse_result.raw_text
    round_cue = bool(re.search(r"往返|回程|返程|回来|周日回|第二天回", raw_text))
    return_date = requested_return
    if return_date is None and round_cue:
        return_date = departure_date + timedelta(days=1)
    elif (
        return_date is not None
        and return_date == departure_date
        and round_cue
        and re.search(r"周日回|第二天回|往返", raw_text)
        and not re.search(r"当天往返|当日往返", raw_text)
    ):
        return_date = departure_date + timedelta(days=1)
    trip_type = TripType.ROUND_TRIP if return_date is not None else TripType.ONE_WAY
    passenger_count_raw = fields.get("passenger_count", 1)
    if (
        isinstance(passenger_count_raw, bool)
        or not isinstance(passenger_count_raw, int)
        or not 1 <= passenger_count_raw <= 5
    ):
        return None
    seat_types = _seat_types(fields)
    train_types = _train_types(fields)
    dep_after_hhmm, dep_before_hhmm = _parse_time_window(
        fields.get("departure_time_window")
    )
    arr_after_hhmm, arr_before_hhmm = _parse_time_window(
        fields.get("arrival_time_window")
    )
    target_segment = fields.get("target_segment")
    use_return_windows = target_segment == "RETURN" and return_date is not None

    def make_segment(
        position: int,
        start: SegmentLocation,
        end: SegmentLocation,
        day: date,
        *,
        windows: bool,
    ) -> PlanSegment | None:
        try:
            constraints = SegmentConstraints(
                departure_date=day,
                departure_after=(
                    _combine(day, dep_after_hhmm)
                    if windows and dep_after_hhmm
                    else None
                ),
                arrival_before=(
                    _combine(day, arr_before_hhmm)
                    if windows and arr_before_hhmm
                    else None
                ),
                train_types=train_types,
                seat_types=seat_types,
            )
        except (ValidationError, ValueError):
            return None
        return PlanSegment(
            position=position,
            origin=start,
            destination=end,
            constraints=constraints,
        )

    first = make_segment(
        1, origin, destination, departure_date, windows=not use_return_windows
    )
    if first is None:
        return None
    segments = [first]
    if trip_type is TripType.ROUND_TRIP:
        assert return_date is not None
        second = make_segment(
            2, destination, origin, return_date, windows=use_return_windows
        )
        if second is None:
            return None
        segments.append(second)
    hard_budget, preferred_budget = _budget_spec(fields.get("budget"))
    timestamp = _session_utc(parse_result)
    plan_id = context.draft_trip_id or uuid.uuid4()
    suffix = "往返" if trip_type is TripType.ROUND_TRIP else "单程"
    try:
        plan = TripPlan(
            id=plan_id,
            title=f"{origin.city}至{destination.city}{suffix}",
            trip_type=trip_type,
            status=TripStatus.DRAFT,
            passengers=_passengers(passenger_count_raw),
            segments=segments,
            hard_budget=hard_budget,
            preferred_budget=preferred_budget,
            constraints=PlanConstraints(),
            revision=1,
            created_at=timestamp,
            updated_at=timestamp,
        )
        params = {"plan": plan.model_dump(mode="json")}
        PlanTripInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id="plan_trip", tool="plan_trip", params=params)


def build_modify_trip_task(
    parse_result: ParseResult,
    fields: dict[str, object],
    binding: ConversationBinding,
) -> TaskDefinition | None:
    ref = _active_plan_ref(binding)
    if ref is None:
        return None
    trip_id, revision = ref
    raw_text = parse_result.raw_text
    changes: dict[str, object] = {}
    stay = _stay_extension_change(parse_result, fields)
    if stay is not None:
        changes["stay_extension"] = stay
    passenger_count = fields.get("passenger_count")
    if (
        isinstance(passenger_count, int)
        and not isinstance(passenger_count, bool)
        and 1 <= passenger_count <= 5
    ):
        changes["passenger_count"] = passenger_count
    budget = _budget_mapping(fields.get("budget"))
    if budget is not None:
        amount_fen, scope, _preferred = budget
        changes["budget"] = {"amount_fen": amount_fen, "scope": scope.value}
    seat_types = _string_list(fields.get("seat_types", fields.get("seat_type")))
    if seat_types and len(seat_types) == 1 and seat_types[0] in {s.value for s in SeatType}:
        changes["seat_type"] = seat_types[0]
    target = fields.get("target_segment")
    target_return = target == "RETURN" or (
        target is None and bool(re.search(r"返程|回程|回来", raw_text))
    )
    departure_day = _parse_day(fields.get("departure_date"))
    return_day = _parse_day(fields.get("return_date"))
    canvas_dates = _canvas_dates(binding)
    segment_changes: dict[int, dict[str, object]] = {}
    if canvas_dates is not None:
        dates = list(canvas_dates)
        changed_dates = False
        if departure_day is not None:
            position = 2 if target_return and return_day is None and len(dates) >= 2 else 1
            dates[position - 1] = departure_day
            changed_dates = True
        if return_day is not None:
            position = 2 if len(dates) >= 2 else 1
            dates[position - 1] = return_day
            changed_dates = True
        if changed_dates:
            changes["dates"] = [item.isoformat() for item in dates]
    else:
        if departure_day is not None:
            position = 2 if target_return and return_day is None else 1
            segment_changes.setdefault(position, {})["departure_date"] = (
                departure_day.isoformat()
            )
        if return_day is not None:
            segment_changes.setdefault(2, {})["departure_date"] = return_day.isoformat()
    target_position = 2 if target_return else 1
    target_day = (
        return_day
        if target_return and return_day is not None
        else canvas_dates[target_position - 1]
        if canvas_dates is not None and len(canvas_dates) >= target_position
        else departure_day or _local_session_date(parse_result)
    )
    dep_after, _dep_before = _parse_time_window(fields.get("departure_time_window"))
    _arr_after, arr_before = _parse_time_window(fields.get("arrival_time_window"))
    combined_departure = _combine(target_day, dep_after)
    combined_arrival = _combine(target_day, arr_before)
    if combined_departure is not None:
        segment_changes.setdefault(target_position, {})["departure_after"] = (
            combined_departure.isoformat()
        )
    if combined_arrival is not None:
        segment_changes.setdefault(target_position, {})["arrival_before"] = (
            combined_arrival.isoformat()
        )
    relative_changes = _relative_shift_change(binding, fields)
    if relative_changes is not None:
        for position, change in relative_changes.items():
            target_change = segment_changes.setdefault(position, {})
            for key, value in change.items():
                target_change.setdefault(key, value)
    if segment_changes:
        changes["segments"] = [
            {"position": position, **segment_change}
            for position, segment_change in sorted(segment_changes.items())
        ]
    if not changes:
        return None
    try:
        parsed_changes = PlanChanges.model_validate(changes)
        params = {
            "trip_id": str(trip_id),
            "revision": revision,
            "changes": parsed_changes.model_dump(
                mode="json", exclude_unset=True, exclude_none=True
            ),
        }
        ModifyTripInput.model_validate(params)
    except ValidationError:
        return None
    return TaskDefinition(task_id="modify_trip", tool="modify_trip", params=params)


__all__ = ["build_modify_trip_task", "build_plan_trip_task"]
