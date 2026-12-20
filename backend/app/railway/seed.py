"""本地模拟铁路目录与确定性种子数据。

全部数据均为本地可控模拟数据，不调用在线铁路 API、不读取在线凭据，不代表实时余票或开行承诺。
站码来源：HKN/AOH/VNP/HGH/GZQ/BJQ/ICW/CUW 复用 W01（#12）已认证验证样本中的真实站码；
其余站码为本地模拟目录的确定性三字码，仅用于本地演示与测试。
车次时刻、席别容量/余票/票价与经停用于覆盖正常、边界、跨午夜、未知值与缺失经停场景。
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, format_config_error
from app.database.session import Database
from app.railway.enums import SeatType
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.railway.schemas import StoredStop, validate_stored_stops

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_SEED_START_DATE = date(2026, 12, 20)
DEFAULT_SEED_END_DATE = date(2027, 6, 30)
SEED_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "railmind:local-simulated-railway:v1")

PLANNED_CITIES: tuple[str, ...] = (
    "北京",
    "上海",
    "武汉",
    "广州",
    "深圳",
    "南京",
    "杭州",
    "长沙",
    "郑州",
    "西安",
    "成都",
    "重庆",
)

W01_VERIFIED_STATION_CODES: frozenset[str] = frozenset(
    {"HKN", "AOH", "VNP", "HGH", "GZQ", "BJQ", "ICW", "CUW"}
)

STATIONS: tuple[tuple[str, str, str], ...] = (
    ("BJP", "北京", "北京"),
    ("VNP", "北京南", "北京"),
    ("BXP", "北京西", "北京"),
    ("SHH", "上海", "上海"),
    ("AOH", "上海虹桥", "上海"),
    ("SNH", "上海南", "上海"),
    ("WHN", "武汉", "武汉"),
    ("HKN", "汉口", "武汉"),
    ("WDN", "武汉东", "武汉"),
    ("GZQ", "广州", "广州"),
    ("IZQ", "广州南", "广州"),
    ("GGQ", "广州东", "广州"),
    ("SZQ", "深圳", "深圳"),
    ("IOQ", "深圳北", "深圳"),
    ("BJQ", "深圳东", "深圳"),
    ("NJH", "南京", "南京"),
    ("NKH", "南京南", "南京"),
    ("HZH", "杭州", "杭州"),
    ("HGH", "杭州东", "杭州"),
    ("HXH", "杭州西", "杭州"),
    ("CSQ", "长沙", "长沙"),
    ("CWQ", "长沙南", "长沙"),
    ("ZZF", "郑州", "郑州"),
    ("ZAF", "郑州东", "郑州"),
    ("XAY", "西安", "西安"),
    ("EAY", "西安北", "西安"),
    ("CDW", "成都", "成都"),
    ("ICW", "成都东", "成都"),
    ("CNW", "成都南", "成都"),
    ("CQW", "重庆", "重庆"),
    ("CUW", "重庆北", "重庆"),
    ("CXW", "重庆西", "重庆"),
)

# 注意：PLANNED_CITIES 有 12 个城市；STATIONS 共 32 条记载（含同城多站）。
STATION_NAMES: dict[str, str] = {code: name for code, name, _city in STATIONS}
STATIONS_BY_CITY: dict[str, list[tuple[str, str]]] = {}
for _code, _name, _city in STATIONS:
    STATIONS_BY_CITY.setdefault(_city, []).append((_code, _name))


def _stop(
    station_name: str,
    *,
    day_offset: int = 0,
    arrival_time: str | None = None,
    departure_time: str | None = None,
    station_code: str | None = None,
) -> dict[str, object]:
    return {
        "station_name": station_name,
        "station_code": station_code,
        "day_offset": day_offset,
        "arrival_time": arrival_time,
        "departure_time": departure_time,
    }


@dataclass(frozen=True)
class SeatDef:
    seat_type: SeatType
    capacity: int
    remaining: int | None
    price_fen: int | None


@dataclass(frozen=True)
class ScheduleDef:
    train_number: str
    origin_code: str
    destination_code: str
    departure_time: time
    arrival_day_offset: int
    arrival_time: time
    inventory: tuple[SeatDef, ...]
    stops: tuple[dict[str, object], ...] | None = None


def _seat(
    seat_type: SeatType,
    capacity: int,
    remaining: int | None,
    price_fen: int | None,
) -> SeatDef:
    return SeatDef(seat_type=seat_type, capacity=capacity, remaining=remaining, price_fen=price_fen)


def _t(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def _sched(
    train_number: str,
    origin_code: str,
    destination_code: str,
    departure: str,
    arrival: str,
    *,
    arrival_day_offset: int = 0,
    inventory: tuple[SeatDef, ...],
    stops: tuple[dict[str, object], ...] | None = None,
) -> ScheduleDef:
    return ScheduleDef(
        train_number=train_number,
        origin_code=origin_code,
        destination_code=destination_code,
        departure_time=_t(departure),
        arrival_day_offset=arrival_day_offset,
        arrival_time=_t(arrival),
        inventory=inventory,
        stops=stops,
    )


_G2368_STOPS = (
    _stop("汉口", departure_time="07:38", station_code="HKN"),
    _stop("红安西", arrival_time="08:07", departure_time="08:09"),
    _stop("麻城北", arrival_time="08:24", departure_time="08:31"),
    _stop("六安", arrival_time="09:19", departure_time="09:22"),
    _stop("合肥南", arrival_time="09:46", departure_time="09:52"),
    _stop("南京南", arrival_time="10:45", departure_time="10:47", station_code="NKH"),
    _stop("镇江", arrival_time="11:15", departure_time="11:21"),
    _stop("常州", arrival_time="11:48", departure_time="11:51"),
    _stop("无锡", arrival_time="12:05", departure_time="12:07"),
    _stop("苏州", arrival_time="12:23", departure_time="12:25"),
    _stop("昆山南", arrival_time="12:37", departure_time="12:39"),
    _stop("上海虹桥", arrival_time="13:02", departure_time="13:02", station_code="AOH"),
)

_G531_STOPS = (
    _stop("北京南", departure_time="06:08", station_code="VNP"),
    _stop("天津南", arrival_time="06:39", departure_time="06:41"),
    _stop("德州东", arrival_time="07:21", departure_time="07:23"),
    _stop("泰安", arrival_time="07:57", departure_time="07:59"),
    _stop("曲阜东", arrival_time="08:18", departure_time="08:20"),
    _stop("徐州东", arrival_time="08:55", departure_time="08:57"),
    _stop("宿州东", arrival_time="09:15", departure_time="09:30"),
    _stop("蚌埠南", arrival_time="09:52", departure_time="09:54"),
    _stop("滁州", arrival_time="10:21", departure_time="10:23"),
    _stop("南京南", arrival_time="10:42", departure_time="10:45", station_code="NKH"),
    _stop("无锡东", arrival_time="11:27", departure_time="11:29"),
    _stop("昆山南", arrival_time="11:46", departure_time="11:48"),
    _stop("上海虹桥", arrival_time="12:04", departure_time="12:04", station_code="AOH"),
)

_G814_STOPS = (
    _stop("杭州东", departure_time="06:50", station_code="HGH"),
    _stop("德清", arrival_time="07:03", departure_time="07:05"),
    _stop("宜兴", arrival_time="07:30", departure_time="07:32"),
    _stop("溧阳", arrival_time="07:43", departure_time="07:45"),
    _stop("溧水", arrival_time="08:01", departure_time="08:03"),
    _stop("南京南", arrival_time="08:19", departure_time="08:22", station_code="NKH"),
    _stop("滁州", arrival_time="08:40", departure_time="08:45"),
    _stop("宿州东", arrival_time="09:31", departure_time="09:33"),
    _stop("枣庄", arrival_time="10:05", departure_time="10:18"),
    _stop("曲阜东", arrival_time="10:42", departure_time="10:45"),
    _stop("济南西", arrival_time="11:18", departure_time="11:20"),
    _stop("德州东", arrival_time="11:44", departure_time="11:46"),
    _stop("沧州西", arrival_time="12:12", departure_time="12:14"),
    _stop("北京南", arrival_time="13:07", departure_time="13:07", station_code="VNP"),
)

_D3058_STOPS = (
    _stop("成都东", departure_time="06:10", station_code="ICW"),
    _stop("遂宁", arrival_time="07:08", departure_time="07:13"),
    _stop("潼南", arrival_time="07:40", departure_time="07:43"),
    _stop("合川", arrival_time="08:06", departure_time="08:09"),
    _stop("重庆北", arrival_time="08:34", departure_time="08:38", station_code="CUW"),
)

_G6201_STOPS = (
    _stop("广州南", departure_time="07:00", station_code="IZQ"),
    _stop("虎门", arrival_time="07:17", departure_time="07:19"),
    _stop("深圳北", arrival_time="07:36", departure_time="07:36", station_code="IOQ"),
)

_D3096_STOPS = (
    _stop("武汉东", departure_time="22:30", station_code="WDN"),
    _stop("合肥南", day_offset=1, arrival_time="01:10", departure_time="01:20"),
    _stop("南京南", day_offset=1, arrival_time="02:40", departure_time="02:50", station_code="NKH"),
    _stop("上海南", day_offset=1, arrival_time="06:30", station_code="SNH"),
)

SCHEDULES: tuple[ScheduleDef, ...] = (
    # 武汉 ↔ 上海（含演示车次 G2368 与跨午夜 D3096）
    _sched(
        "G2368",
        "HKN",
        "AOH",
        "07:38",
        "13:02",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 20, 5, 114500),
            _seat(SeatType.FIRST_CLASS, 60, 11, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 2, 37100),
            _seat(SeatType.NO_SEAT, 50, None, 37100),
        ),
        stops=_G2368_STOPS,
    ),
    _sched(
        "G1022",
        "WHN",
        "AOH",
        "09:00",
        "13:45",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, None, None),
            _seat(SeatType.FIRST_CLASS, 50, 0, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 20, 37100),
        ),
    ),
    _sched(
        "D3012",
        "WDN",
        "SNH",
        "08:15",
        "14:20",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 8, 42000),
            _seat(SeatType.SECOND_CLASS, 80, 30, 26000),
            _seat(SeatType.NO_SEAT, 20, 15, 26000),
        ),
    ),
    _sched(
        "D3096",
        "WDN",
        "SNH",
        "22:30",
        "06:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 12, 24000),
            _seat(SeatType.SOFT_SLEEPER, 20, 4, 52000),
            _seat(SeatType.HARD_SLEEPER, 30, None, 30000),
        ),
        stops=_D3096_STOPS,
    ),
    _sched(
        "G2369",
        "AOH",
        "HKN",
        "14:30",
        "20:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 15, 6, 114500),
            _seat(SeatType.FIRST_CLASS, 50, 12, 59300),
            _seat(SeatType.SECOND_CLASS, 100, 25, 37100),
        ),
    ),
    _sched(
        "D3011",
        "SNH",
        "WDN",
        "21:00",
        "05:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, None, 42000),
            _seat(SeatType.SECOND_CLASS, 80, 16, 26000),
            _seat(SeatType.SOFT_SLEEPER, 18, 3, 48000),
        ),
    ),
    # 北京 ↔ 上海 / 杭州 / 武汉
    _sched(
        "G531",
        "VNP",
        "AOH",
        "06:08",
        "12:04",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 15, 5, 120000),
            _seat(SeatType.FIRST_CLASS, 60, 9, 62000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 39000),
        ),
        stops=_G531_STOPS,
    ),
    _sched(
        "G101",
        "VNP",
        "AOH",
        "08:00",
        "12:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 50, 15, 62000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 39000),
        ),
    ),
    _sched(
        "D701",
        "BJP",
        "SHH",
        "21:00",
        "09:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 24, 5, 68000),
            _seat(SeatType.HARD_SLEEPER, 40, 18, 42000),
            _seat(SeatType.HARD_SEAT, 80, 50, 18000),
        ),
    ),
    _sched(
        "G814",
        "HGH",
        "VNP",
        "06:50",
        "13:07",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 12, 4, 135000),
            _seat(SeatType.FIRST_CLASS, 50, 10, 70000),
            _seat(SeatType.SECOND_CLASS, 100, 28, 45000),
            _seat(SeatType.NO_SEAT, 50, None, 45000),
        ),
        stops=_G814_STOPS,
    ),
    _sched(
        "Z10",
        "HZH",
        "BJP",
        "18:30",
        "09:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 20, 2, 56000),
            _seat(SeatType.HARD_SLEEPER, 40, 12, 32000),
            _seat(SeatType.HARD_SEAT, 60, 40, 16000),
        ),
    ),
    _sched(
        "G501",
        "BXP",
        "WHN",
        "08:00",
        "12:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 12, 5, 105000),
            _seat(SeatType.FIRST_CLASS, 60, 14, 54000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 33000),
        ),
    ),
    _sched(
        "D901",
        "BXP",
        "HKN",
        "21:00",
        "06:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 20, 6, 50000),
            _seat(SeatType.HARD_SLEEPER, 40, 16, 28000),
            _seat(SeatType.SECOND_CLASS, 80, None, 26000),
        ),
    ),
    # 广州 ↔ 深圳 / 长沙，以及杭州 ↔ 上海
    _sched(
        "G6201",
        "IZQ",
        "IOQ",
        "07:00",
        "07:36",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 20, 8000),
            _seat(SeatType.SECOND_CLASS, 100, 60, 5000),
        ),
        stops=_G6201_STOPS,
    ),
    _sched(
        "V1231",
        "GZQ",
        "BJQ",
        "05:31",
        "08:30",
        inventory=(
            _seat(SeatType.HARD_SEAT, 80, 30, 12000),
            _seat(SeatType.NO_SEAT, 40, 10, 12000),
        ),
    ),
    _sched(
        "C7001",
        "GZQ",
        "BJQ",
        "08:10",
        "09:40",
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 22, 6500),
            _seat(SeatType.NO_SEAT, 30, None, 6500),
        ),
    ),
    _sched(
        "G6001",
        "CWQ",
        "IZQ",
        "08:00",
        "10:30",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 3, 52000),
            _seat(SeatType.FIRST_CLASS, 40, 10, 28000),
            _seat(SeatType.SECOND_CLASS, 100, 45, 17000),
        ),
    ),
    _sched(
        "Z201",
        "CSQ",
        "GZQ",
        "23:00",
        "05:00",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 18, 4, 26000),
            _seat(SeatType.HARD_SLEEPER, 36, 14, 15000),
            _seat(SeatType.HARD_SEAT, 60, 28, 8000),
        ),
    ),
    _sched(
        "G6002",
        "IZQ",
        "CWQ",
        "18:00",
        "20:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 8, 28000),
            _seat(SeatType.SECOND_CLASS, 100, 30, 17000),
        ),
    ),
    _sched(
        "G7301",
        "HGH",
        "AOH",
        "07:30",
        "08:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 9, 15000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 9000),
        ),
    ),
    # 南京 ↔ 上海 / 郑州 ↔ 西安
    _sched(
        "G7001",
        "NKH",
        "AOH",
        "08:00",
        "09:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 12, 20000),
            _seat(SeatType.SECOND_CLASS, 100, 50, 12000),
        ),
    ),
    _sched(
        "D5401",
        "NJH",
        "SHH",
        "21:30",
        "00:10",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 16, 4, 22000),
            _seat(SeatType.SECOND_CLASS, 80, 20, 11000),
            _seat(SeatType.NO_SEAT, 30, 10, 11000),
        ),
    ),
    _sched(
        "G2001",
        "ZAF",
        "EAY",
        "08:00",
        "10:00",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 4, 65000),
            _seat(SeatType.FIRST_CLASS, 40, 11, 35000),
            _seat(SeatType.SECOND_CLASS, 100, 30, 22000),
        ),
    ),
    _sched(
        "K601",
        "ZZF",
        "XAY",
        "22:00",
        "05:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.SOFT_SLEEPER, 18, 2, 28000),
            _seat(SeatType.HARD_SLEEPER, 40, 15, 16000),
            _seat(SeatType.HARD_SEAT, 80, 40, 9000),
            _seat(SeatType.NO_SEAT, 40, None, 9000),
        ),
    ),
    # 成都 ↔ 重庆 / 西安 → 成都
    _sched(
        "D3058",
        "ICW",
        "CUW",
        "06:10",
        "08:34",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 10, 16000),
            _seat(SeatType.SECOND_CLASS, 100, 35, 9600),
            _seat(SeatType.NO_SEAT, 40, None, 9600),
        ),
        stops=_D3058_STOPS,
    ),
    _sched(
        "G8501",
        "ICW",
        "CUW",
        "09:00",
        "10:20",
        inventory=(
            _seat(SeatType.BUSINESS_CLASS, 10, 3, 42000),
            _seat(SeatType.FIRST_CLASS, 40, 12, 22000),
            _seat(SeatType.SECOND_CLASS, 100, 40, 14000),
        ),
    ),
    _sched(
        "C6001",
        "CNW",
        "CXW",
        "15:00",
        "16:30",
        inventory=(
            _seat(SeatType.SECOND_CLASS, 80, 24, 11000),
            _seat(SeatType.NO_SEAT, 30, 5, 11000),
        ),
    ),
    _sched(
        "D3057",
        "CUW",
        "ICW",
        "22:00",
        "00:30",
        arrival_day_offset=1,
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 7, 16000),
            _seat(SeatType.SECOND_CLASS, 80, 21, 9600),
            _seat(SeatType.SOFT_SLEEPER, 16, None, 20000),
        ),
    ),
    _sched(
        "G2002",
        "EAY",
        "ICW",
        "09:00",
        "12:30",
        inventory=(
            _seat(SeatType.FIRST_CLASS, 40, 13, 38000),
            _seat(SeatType.SECOND_CLASS, 100, 36, 24000),
        ),
    ),
)


@dataclass(frozen=True)
class SeedSummary:
    start_date: date
    end_date: date
    stations_inserted: int
    stations_existing: int
    services_inserted: int
    services_existing: int
    inventory_inserted: int
    inventory_existing: int


@dataclass(frozen=True)
class _PreparedSchedule:
    definition: ScheduleDef
    stops: list[dict[str, object]] | None


@lru_cache(maxsize=1)
def _prepared_schedules() -> tuple[_PreparedSchedule, ...]:
    prepared: list[_PreparedSchedule] = []
    for schedule in SCHEDULES:
        stops_dicts: list[dict[str, object]] | None = None
        if schedule.stops is not None:
            validated = validate_stored_stops(list(schedule.stops))
            _validate_stop_sequence(schedule, validated)
            stops_dicts = [stop.model_dump(mode="json") for stop in validated]
        prepared.append(_PreparedSchedule(definition=schedule, stops=stops_dicts))
    return tuple(prepared)


def _validate_stop_sequence(schedule: ScheduleDef, stops: list[StoredStop]) -> None:
    if len(stops) < 2:
        raise ValueError(f"{schedule.train_number} 经停信息至少需要始发与终到两站")
    first = stops[0]
    last = stops[-1]
    origin_name = STATION_NAMES[schedule.origin_code]
    destination_name = STATION_NAMES[schedule.destination_code]
    if first.station_name != origin_name or first.day_offset != 0:
        raise ValueError(f"{schedule.train_number} 经停首站与发站不一致")
    if first.departure_time != schedule.departure_time.strftime("%H:%M"):
        raise ValueError(f"{schedule.train_number} 经停首站出发时刻与车次不一致")
    if last.station_name != destination_name:
        raise ValueError(f"{schedule.train_number} 经停末站与到站不一致")
    if (
        last.arrival_time != schedule.arrival_time.strftime("%H:%M")
        or last.day_offset != schedule.arrival_day_offset
    ):
        raise ValueError(f"{schedule.train_number} 经停末站到达时刻与车次不一致")

    previous_departure: int | None = None
    for index, stop in enumerate(stops):
        arrival = _stop_minute(stop.day_offset, stop.arrival_time)
        departure = _stop_minute(stop.day_offset, stop.departure_time)
        if arrival is not None and departure is not None and arrival > departure:
            raise ValueError(f"{schedule.train_number} 第 {index + 1} 站到达晚于出发")
        if previous_departure is not None and arrival is not None and arrival < previous_departure:
            raise ValueError(f"{schedule.train_number} 第 {index + 1} 站时刻早于上一站出发")
        if departure is not None:
            previous_departure = departure
        elif arrival is not None:
            previous_departure = arrival


def _stop_minute(day_offset: int, value: str | None) -> int | None:
    if value is None:
        return None
    hours, minutes = value.split(":")
    return day_offset * 24 * 60 + int(hours) * 60 + int(minutes)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def station_id_for_code(station_code: str) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"station:{station_code}")


def service_id_for(
    train_number: str,
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
) -> uuid.UUID:
    return uuid.uuid5(
        SEED_NAMESPACE,
        f"service:{train_number}:{origin_code}:{destination_code}:{_as_utc(departure_at).isoformat()}",
    )


def inventory_id_for(service_id: uuid.UUID, seat_type: SeatType) -> uuid.UUID:
    return uuid.uuid5(SEED_NAMESPACE, f"inventory:{service_id}:{seat_type.value}")


def _insert_chunks(
    session: Session,
    table: object,
    rows: list[dict[str, object]],
    chunk_size: int = 1000,
) -> None:
    if not rows:
        return
    for start in range(0, len(rows), chunk_size):
        session.execute(table.insert(), rows[start : start + chunk_size])  # type: ignore[attr-defined]


def seed_simulated_railway(
    session: Session,
    *,
    start_date: date = DEFAULT_SEED_START_DATE,
    end_date: date = DEFAULT_SEED_END_DATE,
) -> SeedSummary:
    """确定性地写入缺失的模拟站点、车次实例与库存，不覆盖已有行。"""

    if start_date > end_date:
        raise ValueError("start_date 不能晚于 end_date")
    prepared = _prepared_schedules()

    existing_stations = list(session.scalars(select(Station)))
    station_ids_by_code: dict[str, uuid.UUID] = {
        station.station_code: station.id for station in existing_stations
    }
    station_rows: list[dict[str, object]] = []
    stations_existing = 0
    for station_code, name, city in STATIONS:
        if station_code in station_ids_by_code:
            stations_existing += 1
            continue
        station_uuid = station_id_for_code(station_code)
        station_ids_by_code[station_code] = station_uuid
        station_rows.append(
            {
                "id": station_uuid,
                "station_code": station_code,
                "name": name,
                "city": city,
            }
        )
    _insert_chunks(session, Station.__table__, station_rows)

    existing_service_rows = session.execute(
        select(
            SimulatedService.id,
            SimulatedService.train_number,
            SimulatedService.origin_station_id,
            SimulatedService.destination_station_id,
            SimulatedService.departure_at,
        )
    ).all()
    existing_services: dict[tuple[str, uuid.UUID, uuid.UUID, datetime], uuid.UUID] = {
        (
            row.train_number,
            row.origin_station_id,
            row.destination_station_id,
            _as_utc(row.departure_at),
        ): row.id
        for row in existing_service_rows
    }

    service_rows: list[dict[str, object]] = []
    candidate_services: list[tuple[uuid.UUID, _PreparedSchedule]] = []
    services_inserted = 0
    services_existing = 0
    current_date = start_date
    while current_date <= end_date:
        for item in prepared:
            schedule = item.definition
            origin_id = station_ids_by_code[schedule.origin_code]
            destination_id = station_ids_by_code[schedule.destination_code]
            departure_local = datetime.combine(
                current_date, schedule.departure_time, tzinfo=SHANGHAI_TZ
            )
            arrival_local = datetime.combine(
                current_date + timedelta(days=schedule.arrival_day_offset),
                schedule.arrival_time,
                tzinfo=SHANGHAI_TZ,
            )
            departure_utc = departure_local.astimezone(UTC)
            arrival_utc = arrival_local.astimezone(UTC)
            if arrival_utc <= departure_utc:
                raise ValueError(f"{schedule.train_number} 到达时间必须晚于出发时间")
            natural_key = (
                schedule.train_number,
                origin_id,
                destination_id,
                departure_utc,
            )
            existing_id = existing_services.get(natural_key)
            if existing_id is not None:
                services_existing += 1
                candidate_services.append((existing_id, item))
                continue
            service_uuid = service_id_for(
                schedule.train_number,
                schedule.origin_code,
                schedule.destination_code,
                departure_utc,
            )
            existing_services[natural_key] = service_uuid
            service_rows.append(
                {
                    "id": service_uuid,
                    "train_number": schedule.train_number,
                    "origin_station_id": origin_id,
                    "destination_station_id": destination_id,
                    "departure_at": departure_utc,
                    "arrival_at": arrival_utc,
                    "stops": item.stops,
                }
            )
            candidate_services.append((service_uuid, item))
            services_inserted += 1
        current_date += timedelta(days=1)
    _insert_chunks(session, SimulatedService.__table__, service_rows)

    existing_inventory_rows = session.execute(
        select(SimulatedInventory.service_id, SimulatedInventory.seat_type)
    ).all()
    existing_inventory: set[tuple[uuid.UUID, str]] = {
        (row.service_id, row.seat_type) for row in existing_inventory_rows
    }
    inventory_rows: list[dict[str, object]] = []
    inventory_inserted = 0
    inventory_existing = 0
    for service_uuid, item in candidate_services:
        for seat in item.definition.inventory:
            inventory_key = (service_uuid, seat.seat_type.value)
            if inventory_key in existing_inventory:
                inventory_existing += 1
                continue
            existing_inventory.add(inventory_key)
            inventory_rows.append(
                {
                    "id": inventory_id_for(service_uuid, seat.seat_type),
                    "service_id": service_uuid,
                    "seat_type": seat.seat_type.value,
                    "capacity": seat.capacity,
                    "remaining": seat.remaining,
                    "price_fen": seat.price_fen,
                }
            )
            inventory_inserted += 1
    _insert_chunks(session, SimulatedInventory.__table__, inventory_rows)

    return SeedSummary(
        start_date=start_date,
        end_date=end_date,
        stations_inserted=len(station_rows),
        stations_existing=stations_existing,
        services_inserted=services_inserted,
        services_existing=services_existing,
        inventory_inserted=inventory_inserted,
        inventory_existing=inventory_existing,
    )


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"日期必须是 YYYY-MM-DD：{value}") from error


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(description="初始化本地模拟铁路站点、车次与库存（幂等）")
    parser.add_argument(
        "--start-date",
        "--start",
        dest="start_date",
        type=_parse_date,
        default=DEFAULT_SEED_START_DATE,
        help="模拟车次开始业务日期 YYYY-MM-DD",
    )
    parser.add_argument(
        "--end-date",
        "--end",
        dest="end_date",
        type=_parse_date,
        default=DEFAULT_SEED_END_DATE,
        help="模拟车次结束业务日期 YYYY-MM-DD",
    )
    args = parser.parse_args(argv)
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        try:
            with database.session() as session:
                summary = seed_simulated_railway(
                    session,
                    start_date=args.start_date,
                    end_date=args.end_date,
                )
        except SQLAlchemyError:
            print(
                "模拟铁路数据初始化失败：数据库不可用或尚未迁移，请先运行数据库迁移",
                file=sys.stderr,
            )
            return 1
        except ValueError as error:
            print(f"模拟铁路数据初始化失败：{error}", file=sys.stderr)
            return 1
    finally:
        database.dispose()

    print(
        "模拟铁路数据初始化完成："
        f"{summary.start_date.isoformat()}～{summary.end_date.isoformat()}，"
        f"新增站点 {summary.stations_inserted}（已有 {summary.stations_existing}），"
        f"新增车次 {summary.services_inserted}（已有 {summary.services_existing}），"
        f"新增库存 {summary.inventory_inserted}（已有 {summary.inventory_existing}）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
