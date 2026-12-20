from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.railway.enums import (
    SEAT_TYPE_NAMES,
    SEAT_TYPE_ORDER,
    SOURCE_LOCAL_SIMULATED,
    TRAIN_TYPE_NAMES,
    AvailabilityStatus,
    LocationKind,
    SeatType,
    ToolStatus,
    TrainType,
    train_type_from_number,
)
from app.railway.models import SimulatedInventory, SimulatedService, Station
from app.railway.schemas import (
    AvailabilityData,
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTrainDetailsInput,
    GetTrainDetailsOutput,
    LocationMatch,
    ResolveStationData,
    ResolveStationInput,
    ResolveStationOutput,
    SearchTrainsData,
    SearchTrainsInput,
    SearchTrainsOutput,
    SeatOffer,
    StationInfo,
    ToolError,
    Train,
    TrainDetailsData,
    TrainStop,
    validate_stored_stops,
)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class SessionProvider(Protocol):
    def session(self) -> AbstractContextManager[Session]: ...


def _unavailable_error() -> ToolError:
    return ToolError(
        code="DATA_SOURCE_UNAVAILABLE",
        message="本地模拟铁路数据暂不可用，请稍后重试",
        retryable=True,
    )


def _failed_error() -> ToolError:
    return ToolError(
        code="QUERY_FAILED",
        message="铁路查询处理失败，请稍后重试",
        retryable=False,
    )


def _evaluate_availability(
    remaining: int | None,
    passenger_count: int,
) -> AvailabilityStatus:
    if remaining is None:
        return AvailabilityStatus.UNKNOWN
    if remaining >= passenger_count:
        return AvailabilityStatus.AVAILABLE
    return AvailabilityStatus.INSUFFICIENT


def _seat_offer(
    inventory: SimulatedInventory,
    passenger_count: int,
) -> SeatOffer:
    seat_type = SeatType(inventory.seat_type)
    remaining = inventory.remaining
    return SeatOffer(
        seat_type=seat_type,
        seat_type_name=SEAT_TYPE_NAMES[seat_type],
        price_fen=inventory.price_fen,
        availability=_evaluate_availability(remaining, passenger_count),
        remaining=remaining,
        required_passengers=passenger_count,
    )


def _build_train(
    service: SimulatedService,
    *,
    stations_by_id: dict[object, StationInfo],
    passenger_count: int,
    queried_at: datetime,
    seat_filter: set[SeatType] | None,
) -> Train | None:
    inventory_rows = list(service.inventory_rows)
    if seat_filter is not None:
        inventory_rows = [row for row in inventory_rows if SeatType(row.seat_type) in seat_filter]
    if seat_filter is not None and not inventory_rows:
        return None
    origin_info = stations_by_id.get(service.origin_station_id)
    destination_info = stations_by_id.get(service.destination_station_id)
    if origin_info is None or destination_info is None:
        return None
    train_type = train_type_from_number(service.train_number)
    departure_at = _normalize_utc(service.departure_at)
    arrival_at = _normalize_utc(service.arrival_at)
    duration_minutes = int((arrival_at - departure_at).total_seconds() // 60)
    inventory_rows.sort(key=lambda row: SEAT_TYPE_ORDER[SeatType(row.seat_type)])
    seats = [_seat_offer(row, passenger_count) for row in inventory_rows]
    return Train(
        candidate_id=service.id,
        train_number=service.train_number,
        train_type=train_type,
        train_type_name=TRAIN_TYPE_NAMES[train_type],
        origin_station=origin_info,
        destination_station=destination_info,
        departure_at=departure_at,
        arrival_at=arrival_at,
        duration_minutes=duration_minutes,
        seats=seats,
        source=SOURCE_LOCAL_SIMULATED,
        queried_at=queried_at,
    )


def _build_stops(service: SimulatedService) -> list[TrainStop] | None:
    if service.stops is None:
        return None
    validated = validate_stored_stops(service.stops)
    business_date = _normalize_utc(service.departure_at).astimezone(SHANGHAI_TZ).date()

    def _timestamp(day_offset: int, value: str | None) -> datetime | None:
        if value is None:
            return None
        stop_date = business_date + timedelta(days=day_offset)
        local_dt = datetime.combine(stop_date, time.fromisoformat(value), tzinfo=SHANGHAI_TZ)
        return local_dt.astimezone(UTC)

    return [
        TrainStop(
            sequence=index + 1,
            station_name=stop.station_name,
            station_code=stop.station_code,
            day_offset=stop.day_offset,
            arrival_at=_timestamp(stop.day_offset, stop.arrival_time),
            departure_at=_timestamp(stop.day_offset, stop.departure_time),
        )
        for index, stop in enumerate(validated)
    ]


def _station_info(station: Station) -> StationInfo:
    return StationInfo(
        id=station.id,
        station_code=station.station_code,
        name=station.name,
        city=station.city,
    )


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


@dataclass(frozen=True)
class _ReadContext:
    session: Session
    queried_at: datetime


class RailwayQueryService:
    """绑定只读查询所用数据库与时钟的本地模拟铁路工具服务。

    工具方法只接收 Pydantic 输入模型；会话、授权与执行上下文由服务端绑定，
    不从模型参数传入。
    """

    def __init__(
        self,
        database: SessionProvider,
        *,
        clock: Clock = utc_now,
    ) -> None:
        self._database = database
        self._clock = clock

    def _now(self) -> datetime:
        return _normalize_utc(self._clock())

    def resolve_station(self, payload: ResolveStationInput) -> ResolveStationOutput:
        try:
            queried_at = self._now()
            with self._database.session() as session:
                return self._resolve_station(session, payload, queried_at)
        except SQLAlchemyError:
            return ResolveStationOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable_error(),
                missing_fields=[],
                degraded=False,
            )
        except Exception:
            return ResolveStationOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_failed_error(),
                missing_fields=[],
                degraded=False,
            )

    def _resolve_station(
        self,
        session: Session,
        payload: ResolveStationInput,
        queried_at: datetime,
    ) -> ResolveStationOutput:
        station_rows = list(
            session.scalars(select(Station).order_by(Station.city, Station.station_code))
        )
        stations = [_station_info(station) for station in station_rows]
        matches = resolve_location_matches(stations, payload.name, payload.city)
        if len(matches) == 1:
            data = ResolveStationData(
                query=payload.name,
                city_filter=payload.city,
                match=matches[0],
                candidates=matches,
                source=SOURCE_LOCAL_SIMULATED,
                queried_at=queried_at,
            )
            return ResolveStationOutput(
                status=ToolStatus.SUCCESS,
                data=data,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        if len(matches) > 1:
            data = ResolveStationData(
                query=payload.name,
                city_filter=payload.city,
                match=None,
                candidates=matches,
                source=SOURCE_LOCAL_SIMULATED,
                queried_at=queried_at,
            )
            return ResolveStationOutput(
                status=ToolStatus.NEEDS_INPUT,
                data=data,
                error=None,
                missing_fields=["name"],
                degraded=False,
            )
        data = ResolveStationData(
            query=payload.name,
            city_filter=payload.city,
            match=None,
            candidates=[],
            source=SOURCE_LOCAL_SIMULATED,
            queried_at=queried_at,
        )
        return ResolveStationOutput(
            status=ToolStatus.NO_RESULT,
            data=data,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def search_trains(self, payload: SearchTrainsInput) -> SearchTrainsOutput:
        try:
            queried_at = self._now()
            with self._database.session() as session:
                return self._search_trains(session, payload, queried_at)
        except SQLAlchemyError:
            return SearchTrainsOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable_error(),
                missing_fields=[],
                degraded=False,
            )
        except Exception:
            return SearchTrainsOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_failed_error(),
                missing_fields=[],
                degraded=False,
            )

    def _search_trains(
        self,
        session: Session,
        payload: SearchTrainsInput,
        queried_at: datetime,
    ) -> SearchTrainsOutput:
        station_rows = list(
            session.scalars(select(Station).order_by(Station.city, Station.station_code))
        )
        stations = [_station_info(station) for station in station_rows]
        stations_by_id: dict[object, StationInfo] = {
            info.id: info for info in stations
        }
        origin_matches = resolve_location_matches(stations, payload.origin)
        destination_matches = resolve_location_matches(stations, payload.destination)
        missing_fields: list[str] = []
        candidates: list[LocationMatch] = []
        if len(origin_matches) > 1:
            missing_fields.append("origin")
            candidates.extend(origin_matches)
        if len(destination_matches) > 1:
            missing_fields.append("destination")
            candidates.extend(destination_matches)

        def _data(items: list[Train]) -> SearchTrainsData:
            return SearchTrainsData(
                departure_date=payload.departure_date.isoformat(),
                passenger_count=payload.passenger_count,
                items=items,
                location_candidates=candidates,
                source=SOURCE_LOCAL_SIMULATED,
                queried_at=queried_at,
            )

        if missing_fields:
            return SearchTrainsOutput(
                status=ToolStatus.NEEDS_INPUT,
                data=_data([]),
                error=None,
                missing_fields=missing_fields,
                degraded=False,
            )
        if not origin_matches or not destination_matches:
            return SearchTrainsOutput(
                status=ToolStatus.NO_RESULT,
                data=_data([]),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        origin_match = origin_matches[0]
        destination_match = destination_matches[0]
        if origin_match.kind is LocationKind.CITY:
            origin_ids = {station.id for station in origin_match.stations}
        else:
            assert origin_match.station is not None
            origin_ids = {origin_match.station.id}
        if destination_match.kind is LocationKind.CITY:
            destination_ids = {station.id for station in destination_match.stations}
        else:
            assert destination_match.station is not None
            destination_ids = {destination_match.station.id}

        day_start_local = datetime.combine(payload.departure_date, time.min, tzinfo=SHANGHAI_TZ)
        day_end_local = day_start_local + timedelta(days=1)
        day_start = day_start_local.astimezone(UTC)
        day_end = day_end_local.astimezone(UTC)

        statement = (
            select(SimulatedService)
            .options(selectinload(SimulatedService.inventory_rows))
            .where(
                SimulatedService.origin_station_id.in_(origin_ids),
                SimulatedService.destination_station_id.in_(destination_ids),
                SimulatedService.departure_at >= day_start,
                SimulatedService.departure_at < day_end,
            )
        )
        services = list(session.scalars(statement))
        train_type_filter = set(payload.train_types) if payload.train_types else None
        seat_filter = set(payload.seat_types) if payload.seat_types else None
        trains: list[Train] = []
        for service in services:
            train_type: TrainType = train_type_from_number(service.train_number)
            if train_type_filter is not None and train_type not in train_type_filter:
                continue
            departure_at = _normalize_utc(service.departure_at)
            arrival_at = _normalize_utc(service.arrival_at)
            if payload.departure_after is not None and departure_at < payload.departure_after:
                continue
            if payload.arrival_before is not None and arrival_at > payload.arrival_before:
                continue
            train = _build_train(
                service,
                stations_by_id=stations_by_id,
                passenger_count=payload.passenger_count,
                queried_at=queried_at,
                seat_filter=seat_filter,
            )
            if train is not None:
                trains.append(train)
        trains.sort(
            key=lambda train: (
                train.departure_at,
                train.train_number,
                str(train.candidate_id),
            )
        )
        if not trains:
            return SearchTrainsOutput(
                status=ToolStatus.NO_RESULT,
                data=_data([]),
                error=None,
                missing_fields=[],
                degraded=False,
            )
        return SearchTrainsOutput(
            status=ToolStatus.SUCCESS,
            data=_data(trains),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def get_train_details(self, payload: GetTrainDetailsInput) -> GetTrainDetailsOutput:
        try:
            queried_at = self._now()
            with self._database.session() as session:
                return self._get_train_details(session, payload, queried_at)
        except SQLAlchemyError:
            return GetTrainDetailsOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable_error(),
                missing_fields=[],
                degraded=False,
            )
        except Exception:
            return GetTrainDetailsOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_failed_error(),
                missing_fields=[],
                degraded=False,
            )

    def _get_train_details(
        self,
        session: Session,
        payload: GetTrainDetailsInput,
        queried_at: datetime,
    ) -> GetTrainDetailsOutput:
        service_row = session.scalar(
            select(SimulatedService)
            .options(selectinload(SimulatedService.inventory_rows))
            .where(SimulatedService.id == payload.candidate_id)
        )
        if service_row is None:
            return GetTrainDetailsOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        station_rows = list(
            session.scalars(select(Station).order_by(Station.city, Station.station_code))
        )
        stations_by_id: dict[object, StationInfo] = {
            station.id: _station_info(station) for station in station_rows
        }
        train = _build_train(
            service_row,
            stations_by_id=stations_by_id,
            passenger_count=1,
            queried_at=queried_at,
            seat_filter=None,
        )
        if train is None:
            raise ValueError("模拟车次缺少有效站点数据")
        stops = _build_stops(service_row)
        data = TrainDetailsData(
            train=train,
            stops=stops,
            source=SOURCE_LOCAL_SIMULATED,
            queried_at=queried_at,
        )
        return GetTrainDetailsOutput(
            status=ToolStatus.SUCCESS,
            data=data,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def check_availability(self, payload: CheckAvailabilityInput) -> CheckAvailabilityOutput:
        try:
            queried_at = self._now()
            with self._database.session() as session:
                return self._check_availability(session, payload, queried_at)
        except SQLAlchemyError:
            return CheckAvailabilityOutput(
                status=ToolStatus.UNAVAILABLE,
                data=None,
                error=_unavailable_error(),
                missing_fields=[],
                degraded=False,
            )
        except Exception:
            return CheckAvailabilityOutput(
                status=ToolStatus.FAILED,
                data=None,
                error=_failed_error(),
                missing_fields=[],
                degraded=False,
            )

    def _check_availability(
        self,
        session: Session,
        payload: CheckAvailabilityInput,
        queried_at: datetime,
    ) -> CheckAvailabilityOutput:
        service_row = session.scalar(
            select(SimulatedService)
            .options(selectinload(SimulatedService.inventory_rows))
            .where(SimulatedService.id == payload.candidate_id)
        )
        if service_row is None:
            return CheckAvailabilityOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        seat_value = payload.seat_type.value
        inventory = next(
            (row for row in service_row.inventory_rows if row.seat_type == seat_value),
            None,
        )
        if inventory is None:
            return CheckAvailabilityOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        data = AvailabilityData(
            candidate_id=service_row.id,
            train_number=service_row.train_number,
            seat_type=payload.seat_type,
            seat_type_name=SEAT_TYPE_NAMES[payload.seat_type],
            passenger_count=payload.passenger_count,
            price_fen=inventory.price_fen,
            remaining=inventory.remaining,
            availability=_evaluate_availability(inventory.remaining, payload.passenger_count),
            source=SOURCE_LOCAL_SIMULATED,
            queried_at=queried_at,
        )
        return CheckAvailabilityOutput(
            status=ToolStatus.SUCCESS,
            data=data,
            error=None,
            missing_fields=[],
            degraded=False,
        )


__all__ = [
    "Clock",
    "RailwayQueryService",
    "SessionProvider",
    "resolve_location_matches",
    "utc_now",
]
