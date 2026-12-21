"""确定性规划器：由 ParseResult 字段与只读绑定构造 plan_trip/modify_trip 任务。"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel, ValidationError

from app.agent.state_stage import ConversationBinding
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import AgentContext
from app.agent.tool_schemas import ModifyTripInput, PlanTripInput
from app.core.time import SHANGHAI_TZ
from app.nlp.chinese_numbers import chinese_to_number
from app.nlp.schemas import ParseResult
from app.planning.modification_schemas import PlanChanges
from app.railway.catalog import PLANNED_CITIES, STATIONS
from app.railway.enums import LocationKind, SeatType, TrainType
from app.railway.seed import station_id_for_code
from app.trips.enums import BudgetMode, BudgetScope, TripStatus, TripType
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    PlanConstraints,
    PlanSegment,
    SegmentConstraints,
    SegmentLocation,
    TripPlan,
)
from app.trips.seed import PASSENGER_NAMES, passenger_id_for

_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_STAY_RE = re.compile(
    r"(?:在)?(?P<city>[\u4e00-\u9fff]{2,4}?)(?:多停留|多住)(?P<days>[一二两三四五六七八九十\d]+)?天?"
)
_CHINESE_DAYS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6}


def _dump(value: object) -> object:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else value


def _location_from_value(value: object) -> SegmentLocation | None:
    raw = _dump(value)
    if isinstance(raw, dict):
        kind = str(raw.get("kind", "")).upper()
        city = raw.get("city")
        name = raw.get("name") or raw.get("station_name")
        code = raw.get("station_code")
        if kind == "STATION" or (code and not isinstance(code, bool)):
            station = next(
                (
                    item
                    for item in STATIONS
                    if str(code or "").upper() == item[0]
                    or (name and str(name) == item[1])
                    or (str(name or city or "") + "站" == item[1])
                ),
                None,
            )
            if station is not None:
                return SegmentLocation(
                    kind=LocationKind.STATION,
                    city=station[2],
                    station_id=station_id_for_code(station[0]),
                    station_code=station[0],
                    station_name=station[1],
                )
            return None
        if isinstance(city, str) and city in PLANNED_CITIES:
            return SegmentLocation(kind=LocationKind.CITY, city=city)
        if isinstance(name, str) and name in PLANNED_CITIES:
            return SegmentLocation(kind=LocationKind.CITY, city=name)
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if text in PLANNED_CITIES:
            return SegmentLocation(kind=LocationKind.CITY, city=text)
        core = text[:-1] if text.endswith("站") and len(text) > 1 else text
        station = next(
            (item for item in STATIONS if item[1] == core or item[0] == core.upper()),
            None,
        )
        if station is not None:
            return SegmentLocation(
                kind=LocationKind.STATION,
                city=station[2],
                station_id=station_id_for_code(station[0]),
                station_code=station[0],
                station_name=station[1],
            )
    return None


def _parse_day(value: object) -> date | None:
    raw = _dump(value)
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, str):
        try:
            return date.fromisoformat(raw.strip()[:10])
        except ValueError:
            return None
    return None


def _parse_time_window(value: object) -> tuple[str | None, str | None]:
    raw = _dump(value)
    if not isinstance(raw, dict):
        return None, None
    after = raw.get("after") if isinstance(raw.get("after"), str) else None
    before = raw.get("before") if isinstance(raw.get("before"), str) else None
    return after, before


def _combine(day: date, hhmm: str | None) -> datetime | None:
    if hhmm is None or not _TIME_PATTERN.match(hhmm):
        return None
    try:
        clock = time.fromisoformat(hhmm)
    except ValueError:
        return None
    return datetime.combine(day, clock, tzinfo=SHANGHAI_TZ).astimezone(UTC)


def _session_utc(parse_result: ParseResult) -> datetime:
    try:
        parsed = datetime.fromisoformat(parse_result.session_time)
    except ValueError:
        return datetime.now(UTC)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed.astimezone(UTC)


def _local_session_date(parse_result: ParseResult) -> date:
    return _session_utc(parse_result).astimezone(SHANGHAI_TZ).date()


def _string_list(value: object) -> list[str] | None:
    raw = _dump(value)
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return list(raw)
    return None


def _seat_types(fields: dict[str, object]) -> list[SeatType] | None:
    values = _string_list(fields.get("seat_types", fields.get("seat_type")))
    if values is None:
        return None
    try:
        return [SeatType(item) for item in values]
    except ValueError:
        return None


def _train_types(fields: dict[str, object]) -> list[TrainType] | None:
    values = _string_list(fields.get("train_types", fields.get("train_type")))
    if values is None:
        return None
    try:
        return [TrainType(item) for item in values]
    except ValueError:
        return None


def _budget_mapping(
    value: object,
) -> tuple[int, BudgetScope, bool] | None:
    """返回（金额分，作用域，是否偏好预算）。"""
    raw = _dump(value)
    if isinstance(raw, dict):
        spoken = raw.get("spoken_amount_fen")
        basis = raw.get("basis", "UNKNOWN")
        scope = raw.get("scope", "UNKNOWN")
        constraint = raw.get("constraint", "UNKNOWN")
        total_fen = raw.get("total_fen")
        per_person_fen = raw.get("per_person_fen")
        prefix = raw.get("amount_fen")
    else:
        return None
    amount_fen: int | None = None
    per_person = False
    if isinstance(prefix, int) and not isinstance(prefix, bool) and prefix >= 0:
        amount_fen = prefix
        per_person = basis == "PER_PERSON"
    elif basis == "PER_PERSON" and isinstance(per_person_fen, int):
        amount_fen, per_person = per_person_fen, True
    elif isinstance(total_fen, int) and basis != "PER_PERSON":
        amount_fen, per_person = total_fen, False
    elif isinstance(per_person_fen, int):
        amount_fen, per_person = per_person_fen, True
    elif isinstance(spoken, int) and not isinstance(spoken, bool):
        amount_fen, per_person = spoken, basis == "PER_PERSON"
    if amount_fen is None or amount_fen < 0:
        return None
    if str(scope) == "PER_SEGMENT":
        mapped_scope = (
            BudgetScope.SEGMENT_PER_PERSON if per_person else BudgetScope.SEGMENT_TOTAL
        )
    else:
        mapped_scope = (
            BudgetScope.TRIP_PER_PERSON if per_person else BudgetScope.TRIP_TOTAL
        )
    preferred = str(constraint) == "PREFERENCE"
    return amount_fen, mapped_scope, preferred


def _budget_spec(
    value: object,
) -> tuple[BudgetSpec | None, BudgetSpec | None]:
    mapping = _budget_mapping(value)
    if mapping is None:
        return None, None
    amount_fen, scope, preferred = mapping
    if preferred:
        return None, BudgetSpec(
            amount_fen=amount_fen, scope=scope, mode=BudgetMode.PREFERRED
        )
    return BudgetSpec(amount_fen=amount_fen, scope=scope), None


def _passengers(count: int) -> list[PassengerRecord]:
    return [
        PassengerRecord(
            id=passenger_id_for(position),
            display_name=PASSENGER_NAMES[position - 1],
            position=position,
        )
        for position in range(1, count + 1)
    ]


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


def _active_plan_ref(binding: ConversationBinding) -> tuple[uuid.UUID, int] | None:
    focus_plan = binding.focus.get("active_plan")
    for item in reversed(binding.result_refs):
        kind = item.kind.strip().lower()
        if kind not in {"trip", "plan"} or item.revision is None:
            continue
        try:
            return uuid.UUID(item.id), item.revision
        except ValueError:
            continue
    if isinstance(focus_plan, dict):
        trip_id = focus_plan.get("trip_id")
        revision = focus_plan.get("revision")
        if isinstance(trip_id, str) and isinstance(revision, int) and revision >= 1:
            try:
                return uuid.UUID(trip_id), revision
            except ValueError:
                return None
    return None


def _position_key(item: dict[str, Any]) -> int:
    value = item.get("position")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _canvas_dates(binding: ConversationBinding) -> list[date] | None:
    canvas = binding.focus.get("last_canvas")
    if not isinstance(canvas, dict):
        return None
    segments = canvas.get("segments")
    if not isinstance(segments, list) or not 1 <= len(segments) <= 4:
        return None
    dates: list[date] = []
    dict_segments = [item for item in segments if isinstance(item, dict)]
    for segment in sorted(dict_segments, key=_position_key):
        parsed = _parse_day(segment.get("departure_date"))
        if parsed is None:
            return None
        dates.append(parsed)
    return dates or None


def _stay_extension_change(
    parse_result: ParseResult, fields: dict[str, object]
) -> dict[str, object] | None:
    raw_text = parse_result.raw_text
    if not re.search(r"多停留|多住", raw_text):
        return None
    match = _STAY_RE.search(raw_text)
    city: str | None = None
    days = 1
    if match is not None:
        candidate = match.group("city").strip("在去往到从")
        if candidate:
            city = candidate
        days_raw = match.group("days")
        if days_raw:
            if days_raw.isdigit():
                days = int(days_raw)
            elif days_raw in _CHINESE_DAYS:
                days = _CHINESE_DAYS[days_raw]
            else:
                parsed = chinese_to_number(days_raw)
                if parsed is not None:
                    days = int(parsed)
    if city is None:
        destination = _location_from_value(fields.get("destination"))
        if destination is not None:
            city = destination.city
    if city is None or not 1 <= days <= 60:
        return None
    for known in PLANNED_CITIES:
        if known in raw_text:
            city = known
            break
    return {"city": city, "extra_days": days}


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
    if segment_changes and "dates" not in changes:
        changes["segments"] = [
            {"position": position, **segment_change}
            for position, segment_change in sorted(segment_changes.items())
        ]
    elif segment_changes and "dates" in changes:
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
