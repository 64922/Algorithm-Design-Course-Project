"""???????????/???????? trip_plan_intent ???????????"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from pydantic import BaseModel

from app.agent.state_stage import ConversationBinding
from app.core.time import SHANGHAI_TZ
from app.nlp.chinese_numbers import chinese_to_number
from app.nlp.schemas import ParseResult
from app.railway.catalog import PLANNED_CITIES, STATIONS
from app.railway.enums import LocationKind, SeatType, TrainType
from app.railway.seed import station_id_for_code
from app.trips.enums import BudgetMode, BudgetScope
from app.trips.schemas import (
    BudgetSpec,
    PassengerRecord,
    SegmentLocation,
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


def _parse_leg_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed.astimezone(UTC)


def _canvas_segments(binding: ConversationBinding) -> list[dict[str, Any]] | None:
    canvas = binding.focus.get("last_canvas")
    if not isinstance(canvas, dict):
        return None
    segments = canvas.get("segments")
    if not isinstance(segments, list) or not segments:
        return None
    dict_segments = [item for item in segments if isinstance(item, dict)]
    if not dict_segments:
        return None
    return sorted(dict_segments, key=_position_key)


def _segment_position(segment: dict[str, Any], fallback: int) -> int:
    raw = segment.get("position")
    if isinstance(raw, int) and not isinstance(raw, bool) and 1 <= raw <= 4:
        return raw
    return fallback


def _relative_shift_spec(
    fields: dict[str, object],
) -> tuple[str, int, str] | None:
    raw = _dump(fields.get("relative_time_shift"))
    if not isinstance(raw, dict):
        return None
    direction = raw.get("direction")
    minutes = raw.get("minutes")
    target = raw.get("target_segment", "SEGMENTS")
    if direction not in {"LATER", "EARLIER"}:
        return None
    if (
        isinstance(minutes, bool)
        or not isinstance(minutes, int)
        or not 1 <= minutes <= 1440
    ):
        return None
    if target not in {"RETURN", "OUTBOUND", "SEGMENTS"}:
        target = "SEGMENTS"
    return str(direction), minutes, str(target)


def _relative_shift_change(
    binding: ConversationBinding, fields: dict[str, object]
) -> dict[int, dict[str, object]] | None:
    spec = _relative_shift_spec(fields)
    if spec is None:
        return None
    direction, minutes, target = spec
    segments = _canvas_segments(binding)
    if segments is None:
        return None
    if target == "RETURN":
        if len(segments) < 2:
            return None
        index, segment = len(segments) - 1, segments[-1]
    elif target == "OUTBOUND":
        index, segment = 0, segments[0]
    else:
        if len(segments) != 1:
            return None
        index, segment = 0, segments[0]
    position = _segment_position(segment, index + 1)
    raw_legs = segment.get("legs")
    legs = (
        sorted(
            [item for item in raw_legs if isinstance(item, dict)],
            key=_position_key,
        )
        if isinstance(raw_legs, list)
        else []
    )
    constraints = segment.get("constraints")
    constraint_map = constraints if isinstance(constraints, dict) else {}
    delta = timedelta(minutes=minutes)
    if direction == "LATER":
        base = (
            _parse_leg_datetime(legs[0].get("departure_at")) if legs else None
        ) or _parse_leg_datetime(constraint_map.get("departure_after"))
        if base is None:
            return None
        return {position: {"departure_after": (base + delta).astimezone(UTC).isoformat()}}
    base = (
        _parse_leg_datetime(legs[-1].get("arrival_at")) if legs else None
    ) or _parse_leg_datetime(constraint_map.get("arrival_before"))
    if base is None:
        return None
    return {position: {"arrival_before": (base - delta).astimezone(UTC).isoformat()}}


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
