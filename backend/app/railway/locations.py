"""本地模拟铁路城市/车站名称解析规则（纯函数，不访问数据库）。"""

from __future__ import annotations

from app.railway.enums import LocationKind
from app.railway.schemas import LocationMatch, StationInfo


def _city_match(city: str, stations: list[StationInfo]) -> LocationMatch:
    city_stations = sorted(
        (station for station in stations if station.city == city),
        key=lambda station: (station.station_code, station.name),
    )
    return LocationMatch(
        kind=LocationKind.CITY,
        city=city,
        station=None,
        stations=city_stations,
        canonical_query=city,
        label=f"城市：{city}（{len(city_stations)} 个车站）",
    )


def _station_match(station: StationInfo) -> LocationMatch:
    return LocationMatch(
        kind=LocationKind.STATION,
        city=station.city,
        station=station,
        stations=[station],
        canonical_query=station.station_code,
        label=f"车站：{station.name}（{station.city}）",
    )


def _match_city_filter(city_filter: str | None, cities: set[str]) -> tuple[str | None, bool]:
    """返回（规范城市名，是否已知）。None 表示未指定城市过滤。"""
    if city_filter is None:
        return None, True
    candidate = city_filter
    if candidate.endswith("市") and len(candidate) > 1:
        candidate = candidate[:-1]
    if candidate in cities:
        return candidate, True
    return None, False


def resolve_location_matches(
    stations: list[StationInfo],
    raw_name: str,
    city_filter: str | None = None,
) -> list[LocationMatch]:
    """按明确规则解析城市或车站；返回 0/1/多个候选，绝不自选第一个。"""

    query = " ".join(raw_name.split())
    if not query:
        return []
    cities = {station.city for station in stations}
    filter_city, filter_known = _match_city_filter(city_filter, cities)
    if not filter_known:
        return []

    has_station_suffix = query.endswith("站") and len(query) > 1
    core = query[:-1].strip() if has_station_suffix else query
    if not core:
        return []

    # 规则 1：无“站”后缀且不带 city 过滤时，精确城市名（或“市”后缀）解析为城市级范围。
    if filter_city is None and not has_station_suffix:
        city_name: str | None = None
        if core in cities:
            city_name = core
        elif core.endswith("市") and len(core) > 1 and core[:-1] in cities:
            city_name = core[:-1]
        if city_name is not None:
            return [_city_match(city_name, stations)]

    # 规则 2：精确站名（含“站”后缀或带 city 过滤时优先站名，如“武汉站”“武汉”+city=武汉）。
    def _in_scope(station: StationInfo) -> bool:
        return filter_city is None or station.city == filter_city

    exact_stations = sorted(
        (station for station in stations if _in_scope(station) and station.name == core),
        key=lambda station: (station.city, station.station_code, station.name),
    )
    if exact_stations:
        return [_station_match(station) for station in exact_stations]

    # 规则 3：精确三字站码（忽略大小写）。
    upper_core = core.upper()
    exact_codes = sorted(
        (
            station
            for station in stations
            if _in_scope(station) and station.station_code.upper() == upper_core
        ),
        key=lambda station: (station.city, station.station_code, station.name),
    )
    if exact_codes:
        return [_station_match(station) for station in exact_codes]

    # 规则 4：部分匹配（名称包含输入）。无 city 过滤时同时考虑城市名与站名；
    # 多个候选时返回 NEEDS_INPUT，由调用方/用户决定。
    lower_core = core.lower()
    matches: list[LocationMatch] = []
    if filter_city is None:
        partial_cities = sorted(city for city in cities if lower_core in city.lower())
        matches.extend(_city_match(city, stations) for city in partial_cities)
    partial_stations = sorted(
        (
            station
            for station in stations
            if _in_scope(station)
            and (lower_core in station.name.lower() or lower_core in station.station_code.lower())
        ),
        key=lambda station: (station.city, station.station_code, station.name),
    )
    matches.extend(_station_match(station) for station in partial_stations)
    return matches


__all__ = ["resolve_location_matches"]
