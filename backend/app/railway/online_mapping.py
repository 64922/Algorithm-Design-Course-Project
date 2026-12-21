"""极速数据响应到 RailMind 标准化车次/席别/经停的映射（纯函数）。

严格遵循 W01 验证结论与在线契约：站码缺失按本地目录名称映射，仍未知使用确定性
UUID/占位代码；时间按 Asia/Shanghai 转 UTC；金额元转整数分、缺失保持 null；
余票“有/充足”保持未知；经停站码缺失保持 null；缺失字段不编造。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.core.time import SHANGHAI_TZ, to_utc
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    SEAT_TYPE_ORDER,
    SOURCE_ONLINE_JISU,
    TRAIN_TYPE_NAMES,
    AvailabilityStatus,
    SeatType,
    train_type_from_number,
)
from app.railway.online_errors import malformed_error
from app.railway.schemas import SeatOffer, StationInfo, Train, TrainStop

_DASH_MARKERS = {"-", "--", "---", "----", "—", "——"}
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_DIGITS_RE = re.compile(r"^\d+$")
_DURATION_CLOCK_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::\d{2})?$")
_DURATION_CN_RE = re.compile(
    r"^(?:(\d+)\s*(?:小时|时|h))?\s*(?:(\d+)\s*(?:分钟|分|min))?$"
)

SEAT_FIELDS: dict[SeatType, tuple[tuple[str, ...], tuple[str, ...]]] = {
    SeatType.BUSINESS_CLASS: (("pricesw",), ("numsw",)),
    SeatType.FIRST_CLASS: (("priceyd",), ("numyd",)),
    SeatType.SECOND_CLASS: (("priceed",), ("numed",)),
    SeatType.SOFT_SLEEPER: (
        ("pricerw", "pricerw1", "pricerw2"),
        ("numrw", "numrw1", "numrw2"),
    ),
    SeatType.HARD_SLEEPER: (
        ("priceyw", "priceyw1", "priceyw2", "priceyw3"),
        ("numyw", "numyw1", "numyw2", "numyw3"),
    ),
    SeatType.HARD_SEAT: (("priceyz",), ("numyz",)),
    SeatType.NO_SEAT: (("pricewz",), ("numwz",)),
}


@dataclass(frozen=True)
class StationDirectory:
    """本地 12 城 32 站目录索引，用于在线站码/站名归一。"""

    by_code: dict[str, StationInfo]
    by_name: dict[str, StationInfo]

    @classmethod
    def from_stations(cls, stations: list[StationInfo]) -> StationDirectory:
        return cls(
            by_code={item.station_code.upper(): item for item in stations if item.station_code},
            by_name={item.name: item for item in stations if item.name},
        )

    def resolve(self, name: object, code: object) -> StationInfo:
        clean_name = str(name or "").strip()
        clean_code = str(code or "").strip().upper()
        if clean_code and clean_code in self.by_code:
            return self.by_code[clean_code]
        if clean_name and clean_name in self.by_name:
            local = self.by_name[clean_name]
            if not clean_code:
                return local
            # 站码存在但不在本地目录：保留在线原始站码，不伪造为本地模拟站码。
            city = local.city
            station_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"railmind:online:jisu:station:{clean_code}:{clean_name}",
            )
            return StationInfo(
                id=station_id,
                station_code=clean_code,
                name=clean_name,
                city=city,
            )
        if not clean_name:
            raise ValueError("在线车站名称缺失")
        if clean_code:
            station_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"railmind:online:jisu:station:{clean_code}:{clean_name}",
            )
            return StationInfo(
                id=station_id,
                station_code=clean_code,
                name=clean_name,
                city="未知",
            )
        station_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"railmind:online:jisu:station:{clean_name}"
        )
        placeholder_code = f"JS{station_id.hex[:4].upper()}"
        return StationInfo(
            id=station_id,
            station_code=placeholder_code,
            name=clean_name,
            city="未知",
        )


def online_candidate_id(
    train_number: str,
    from_code: str,
    to_code: str,
    departure_date: date,
    departure_time: str,
) -> uuid.UUID:
    key = (
        f"railmind:online:jisu:{train_number.strip().upper()}:"
        f"{from_code.strip().upper()}:{to_code.strip().upper()}:"
        f"{departure_date.strftime('%Y%m%d')}:{departure_time}"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, key)


def parse_price_fen(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in _DASH_MARKERS or text == "无":
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if amount <= 0:
        return None
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def parse_duration_minutes(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in _DASH_MARKERS:
        return None
    clock_match = _DURATION_CLOCK_RE.fullmatch(text)
    if clock_match:
        return int(clock_match.group(1)) * 60 + int(clock_match.group(2))
    cn_match = _DURATION_CN_RE.fullmatch(text)
    if cn_match and (cn_match.group(1) is not None or cn_match.group(2) is not None):
        return int(cn_match.group(1) or 0) * 60 + int(cn_match.group(2) or 0)
    if _DIGITS_RE.fullmatch(text):
        return int(text)
    return None


def parse_int_or_none(value: object) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else None


def _parse_hhmm(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in _DASH_MARKERS:
        return None
    match = _HHMM_RE.fullmatch(text)
    if match is None:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    if hours > 23 or minutes > 59:
        return None
    return f"{hours:02d}:{minutes:02d}"


def _to_minutes(value: str | None) -> int | None:
    if value is None:
        return None
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _local_to_utc(day: date, clock: str | None) -> datetime | None:
    if clock is None:
        return None
    hours, minutes = (int(part) for part in clock.split(":"))
    local = datetime.combine(
        day, time(hour=hours, minute=minutes), tzinfo=SHANGHAI_TZ
    )
    return local.astimezone(UTC)


def _map_availability(raw: object, passenger_count: int) -> tuple[int | None, AvailabilityStatus]:
    if raw is None:
        return None, AvailabilityStatus.UNKNOWN
    text = str(raw).strip()
    if text == "无":
        return 0, AvailabilityStatus.INSUFFICIENT
    if _DIGITS_RE.fullmatch(text):
        remaining = int(text)
        if remaining >= passenger_count:
            return remaining, AvailabilityStatus.AVAILABLE
        return remaining, AvailabilityStatus.INSUFFICIENT
    # “有/充足”没有具体张数：按契约保持余量未知，不当作可用。
    return None, AvailabilityStatus.UNKNOWN


def map_seats(record: dict[str, object], passenger_count: int) -> list[SeatOffer]:
    offers: list[SeatOffer] = []
    for seat_type in SeatType:
        price_fields, num_fields = SEAT_FIELDS[seat_type]
        if not any(field in record for field in price_fields + num_fields):
            continue
        num_present = [field for field in num_fields if field in record]
        if num_present:
            raw_num = record.get(num_present[0])
            marker = "" if raw_num is None else str(raw_num).strip()
            if marker in _DASH_MARKERS:
                continue
            remaining, availability = _map_availability(raw_num, passenger_count)
        else:
            remaining, availability = None, AvailabilityStatus.UNKNOWN
        prices = [
            parse_price_fen(record.get(field, None))
            for field in price_fields
            if field in record
        ]
        valid_prices = [price for price in prices if price is not None]
        primary_price = min(valid_prices) if valid_prices else None
        offers.append(
            SeatOffer(
                seat_type=seat_type,
                seat_type_name=SEAT_TYPE_NAMES[seat_type],
                price_fen=primary_price,
                availability=availability,
                remaining=remaining,
                required_passengers=passenger_count,
            )
        )
    offers.sort(key=lambda item: SEAT_TYPE_ORDER[item.seat_type])
    return offers


def extract_ticket_records(payload: dict[str, object]) -> list[dict[str, object]]:
    result = payload.get("result")
    if result is None or result == "":
        return []
    if isinstance(result, list):
        raw_items: object = result
    elif isinstance(result, dict):
        raw_items = result.get("list")
        if raw_items is None:
            return []
        if not isinstance(raw_items, list):
            raise malformed_error()
    else:
        raise malformed_error()
    assert isinstance(raw_items, list)
    return [dict(item) for item in raw_items if isinstance(item, dict)]


def extract_line_records(payload: dict[str, object]) -> list[dict[str, object]]:
    result = payload.get("result")
    if result is None or result == "":
        return []
    if not isinstance(result, dict):
        raise malformed_error()
    raw_items = result.get("list")
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise malformed_error()
    return [dict(item) for item in raw_items if isinstance(item, dict)]



def map_ticket_record(
    record: dict[str, object],
    *,
    departure_date: date,
    stations: StationDirectory,
    passenger_count: int,
    queried_at: datetime,
) -> Train | None:
    train_number = str(record.get("trainno") or "").strip()
    if not train_number:
        return None
    departure_clock = _parse_hhmm(record.get("departuretime"))
    if departure_clock is None:
        return None
    departure_local = datetime.combine(
        departure_date,
        time(
            hour=int(departure_clock[:2]),
            minute=int(departure_clock[3:]),
        ),
        tzinfo=SHANGHAI_TZ,
    )
    arrival_clock = _parse_hhmm(record.get("arrivaltime"))
    duration = parse_duration_minutes(record.get("costtime"))
    if duration is not None:
        arrival_local = departure_local + timedelta(minutes=duration)
        duration_minutes = duration
    elif arrival_clock is not None:
        arrival_local = datetime.combine(
            departure_date,
            time(hour=int(arrival_clock[:2]), minute=int(arrival_clock[3:])),
            tzinfo=SHANGHAI_TZ,
        )
        if arrival_local < departure_local:
            arrival_local += timedelta(days=1)
        duration_minutes = int((arrival_local - departure_local).total_seconds() // 60)
    else:
        return None
    origin_name = record.get("station") or record.get("departstation")
    dest_name = record.get("endstation") or record.get("terminalstation")
    if not str(origin_name or "").strip() or not str(dest_name or "").strip():
        return None
    origin_info = stations.resolve(origin_name, record.get("stationcode"))
    destination_info = stations.resolve(dest_name, record.get("endstationcode"))
    seats = map_seats(record, passenger_count)
    if not seats:
        return None
    departure_at = departure_local.astimezone(UTC)
    arrival_at = arrival_local.astimezone(UTC)
    train_type = train_type_from_number(train_number)
    return Train(
        candidate_id=online_candidate_id(
            train_number,
            origin_info.station_code,
            destination_info.station_code,
            departure_date,
            departure_clock,
        ),
        train_number=train_number,
        train_type=train_type,
        train_type_name=TRAIN_TYPE_NAMES[train_type],
        origin_station=origin_info,
        destination_station=destination_info,
        departure_at=departure_at,
        arrival_at=to_utc(arrival_at),
        duration_minutes=max(0, duration_minutes),
        seats=seats,
        source=SOURCE_ONLINE_JISU,
        queried_at=to_utc(queried_at),
    )


def raw_ticket_identity(record: dict[str, object]) -> dict[str, str]:
    return {
        "trainno": str(record.get("trainno") or "").strip().upper(),
        "origin_code": str(record.get("stationcode") or "").strip().upper(),
        "origin_name": str(record.get("station") or record.get("departstation") or "").strip(),
        "dest_code": str(record.get("endstationcode") or "").strip().upper(),
        "dest_name": str(record.get("endstation") or record.get("terminalstation") or "").strip(),
    }


def map_line_stops(
    payload: dict[str, object],
    *,
    business_date: date,
) -> list[TrainStop] | None:
    records = extract_line_records(payload)
    if not records:
        return None
    indexed = [
        (parse_int_or_none(item.get("sequenceno")), index, item)
        for index, item in enumerate(records)
    ]
    indexed.sort(key=lambda row: (row[0] if row[0] is not None else 10**9, row[1]))
    stops: list[TrainStop] = []
    day_offset = 0
    previous_minutes: int | None = None
    for _sequence, _index, item in indexed:
        station_name = str(item.get("station") or "").strip()
        if not station_name:
            continue
        arrival_clock = _parse_hhmm(item.get("arrivaltime"))
        departure_clock = _parse_hhmm(item.get("departuretime"))
        first_clock = arrival_clock or departure_clock
        first_minutes = _to_minutes(first_clock)
        if (
            first_minutes is not None
            and previous_minutes is not None
            and first_minutes < previous_minutes
        ):
            day_offset += 1
        stop_date = business_date + timedelta(days=day_offset)
        station_code_raw = str(item.get("stationcode") or "").strip()
        station_code = station_code_raw or None
        stops.append(
            TrainStop(
                sequence=len(stops) + 1,
                station_name=station_name,
                station_code=station_code,
                day_offset=day_offset,
                arrival_at=_local_to_utc(stop_date, arrival_clock),
                departure_at=_local_to_utc(stop_date, departure_clock),
            )
        )
        last_clock = departure_clock or arrival_clock
        last_minutes = _to_minutes(last_clock)
        if last_minutes is not None:
            previous_minutes = last_minutes
    return stops or None


__all__ = [
    "SEAT_FIELDS",
    "StationDirectory",
    "extract_line_records",
    "extract_ticket_records",
    "map_line_stops",
    "map_seats",
    "map_ticket_record",
    "online_candidate_id",
    "parse_duration_minutes",
    "parse_int_or_none",
    "parse_price_fen",
    "raw_ticket_identity",
]
