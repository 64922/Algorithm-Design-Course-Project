"""本地模拟铁路静态目录、站点与车次计划定义。

全部数据均为本地可控模拟数据，不调用在线铁路 API、不读取在线凭据，不代表实时余票或开行承诺。
站码来源：HKN/AOH/VNP/HGH/GZQ/BJQ/ICW/CUW 复用 W01（#12）已认证验证样本中的真实站码；
其余站码为本地模拟目录的确定性三字码，仅用于本地演示与测试。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, time

from app.railway.enums import SeatType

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

