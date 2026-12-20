"""本地 12 城 / 32 站目录解析与车型、席别、车次号归一化。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.nlp.schemas import LocationValue
from app.railway.catalog import PLANNED_CITIES, STATIONS
from app.railway.enums import SeatType, TrainType

CITY_SET = frozenset(PLANNED_CITIES)
STATION_MAP: dict[str, tuple[str, str]] = {
    name: (code, city) for code, name, city in STATIONS
}
CITY_STATIONS: dict[str, list[tuple[str, str]]] = {}
for _code, _name, _city in STATIONS:
    CITY_STATIONS.setdefault(_city, []).append((_code, _name))
for _city in CITY_STATIONS:
    CITY_STATIONS[_city].sort()

_LOCATION_ALIASES: tuple[str, ...] = tuple(
    sorted(set(PLANNED_CITIES) | set(STATION_MAP), key=len, reverse=True)
)

SEAT_ALIASES: dict[str, SeatType] = {
    "商务座": SeatType.BUSINESS_CLASS,
    "一等座": SeatType.FIRST_CLASS,
    "头等座": SeatType.FIRST_CLASS,
    "二等座": SeatType.SECOND_CLASS,
    "软卧": SeatType.SOFT_SLEEPER,
    "硬卧": SeatType.HARD_SLEEPER,
    "硬座": SeatType.HARD_SEAT,
    "无座": SeatType.NO_SEAT,
    "站票": SeatType.NO_SEAT,
}
TRAIN_TYPE_ALIASES: dict[str, TrainType] = {
    "高铁": TrainType.G,
    "高速铁路": TrainType.G,
    "动车组": TrainType.D,
    "动车": TrainType.D,
    "城际": TrainType.C,
    "直达特快": TrainType.Z,
    "直达": TrainType.Z,
    "特快": TrainType.T,
    "快速": TrainType.K,
    "普快": TrainType.K,
}

def resolve_location_name(raw_name: str) -> LocationValue | None:
    name = " ".join(raw_name.split())
    if not name:
        return None
    has_suffix = name.endswith("站") and len(name) > 1
    core = name[:-1].strip() if has_suffix else name
    if not core:
        return None
    if not has_suffix:
        if core in CITY_SET:
            stations = [f"{code}:{station}" for code, station in CITY_STATIONS[core]]
            return LocationValue(
                kind="CITY", city=core, name=core, station_code=None, candidates=stations
            )
        if core.endswith("市") and core[:-1] in CITY_SET and len(core) > 1:
            city = core[:-1]
            stations = [f"{code}:{station}" for code, station in CITY_STATIONS[city]]
            return LocationValue(
                kind="CITY", city=city, name=city, station_code=None, candidates=stations
            )
    station = STATION_MAP.get(core)
    if station is not None:
        code, city = station
        return LocationValue(
            kind="STATION", city=city, name=core, station_code=code, candidates=[]
        )
    upper = core.upper()
    for station_name, (code, city) in STATION_MAP.items():
        if code.upper() == upper:
            return LocationValue(
                kind="STATION", city=city, name=station_name, station_code=code, candidates=[]
            )
    return None


@dataclass(frozen=True)
class LocationSpan:
    text: str
    start: int
    end: int
    value: LocationValue


def find_location_spans(text: str) -> list[LocationSpan]:
    spans: list[LocationSpan] = []
    index = 0
    while index < len(text):
        matched: tuple[int, str] | None = None
        for alias in _LOCATION_ALIASES:
            if text.startswith(alias, index):
                end = index + len(alias)
                raw = alias
                if end < len(text) and text[end] == "站":
                    end += 1
                    raw += "站"
                matched = (end, raw)
                break
        if matched is None:
            index += 1
            continue
        end, raw = matched
        value = resolve_location_name(raw)
        if value is not None:
            spans.append(LocationSpan(text=text[index:end], start=index, end=end, value=value))
        index = end
    return spans

@dataclass(frozen=True)
class AliasMatch:
    raw: str
    start: int
    end: int
    value: str


def find_seat_types(text: str) -> list[AliasMatch]:
    aliases = sorted(SEAT_ALIASES, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(alias) for alias in aliases))
    return [
        AliasMatch(match.group(0), match.start(), match.end(), SEAT_ALIASES[match.group(0)].value)
        for match in pattern.finditer(text)
    ]


def find_train_types(text: str) -> list[AliasMatch]:
    aliases = sorted(TRAIN_TYPE_ALIASES, key=len, reverse=True)
    pattern = re.compile("(?:" + "|".join(re.escape(alias) for alias in aliases) + r")(?!站)")
    results = [
        AliasMatch(
            match.group(0), match.start(), match.end(),
            TRAIN_TYPE_ALIASES[match.group(0)].value,
        )
        for match in pattern.finditer(text)
    ]
    occupied = [(item.start, item.end) for item in results]
    letter_pattern = re.compile(r"([GDCZTK])字头", re.IGNORECASE)
    for match in letter_pattern.finditer(text):
        if any(match.start() < end and match.end() > start for start, end in occupied):
            continue
        results.append(AliasMatch(
            match.group(0), match.start(), match.end(), match.group(1).upper()
        ))
    results.sort(key=lambda item: item.start)
    return results


def find_train_number(text: str) -> AliasMatch | None:
    match = re.search(r"(?<![A-Za-z0-9])([GDCZTK])\s?(\d{1,4})(?![0-9])", text, re.IGNORECASE)
    if match is None:
        return None
    canonical = f"{match.group(1).upper()}{match.group(2)}"
    return AliasMatch(match.group(0), match.start(), match.end(), canonical)
