from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, time, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.time import SHANGHAI_TZ, to_utc, utc_now
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    SOURCE_LOCAL_SIMULATED,
    LocationKind,
    SeatType,
    ToolStatus,
    TrainType,
    train_type_from_number,
)
from app.railway.locations import resolve_location_matches
from app.railway.models import SimulatedService, Station
from app.railway.queries import (
    build_stops,
    build_train,
    evaluate_availability,
    station_info,
)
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
    StationInfo,
    ToolError,
    Train,
    TrainDetailsData,
)

logger = logging.getLogger("railmind.railway")

Clock = Callable[[], datetime]

OutputT = TypeVar("OutputT", bound=BaseModel)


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


def _error_output(
    output_type: type[OutputT], status: ToolStatus, error: ToolError
) -> OutputT:
    return output_type.model_validate(
        {
            "status": status,
            "data": None,
            "error": error,
            "missing_fields": [],
            "degraded": False,
        }
    )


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
        return to_utc(self._clock())

    def _execute(
        self,
        operation: str,
        output_type: type[OutputT],
        call: Callable[[Session, datetime], OutputT],
    ) -> OutputT:
        """统一绑定只读会话并脱敏处理异常；日志只保留操作与错误类型。"""
        try:
            queried_at = self._now()
            with self._database.session() as session:
                return call(session, queried_at)
        except SQLAlchemyError as error:
            logger.warning(
                "railway tool %s unavailable: %s", operation, type(error).__name__
            )
            return _error_output(output_type, ToolStatus.UNAVAILABLE, _unavailable_error())
        except Exception as error:
            logger.error("railway tool %s failed: %s", operation, type(error).__name__)
            return _error_output(output_type, ToolStatus.FAILED, _failed_error())

    def resolve_station(self, payload: ResolveStationInput) -> ResolveStationOutput:
        return self._execute(
            "resolve_station",
            ResolveStationOutput,
            lambda session, queried_at: self._resolve_station(session, payload, queried_at),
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
        stations = [station_info(station) for station in station_rows]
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
        return self._execute(
            "search_trains",
            SearchTrainsOutput,
            lambda session, queried_at: self._search_trains(session, payload, queried_at),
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
        stations = [station_info(station) for station in station_rows]
        stations_by_id: dict[uuid.UUID, StationInfo] = {info.id: info for info in stations}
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

        # 业务日边界先按上海本地时间构造，再统一归一为 UTC。
        day_start_local = datetime.combine(payload.departure_date, time.min, tzinfo=SHANGHAI_TZ)
        day_end_local = day_start_local + timedelta(days=1)
        day_start = to_utc(day_start_local)
        day_end = to_utc(day_end_local)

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
            departure_at = to_utc(service.departure_at)
            arrival_at = to_utc(service.arrival_at)
            if payload.departure_after is not None and departure_at < payload.departure_after:
                continue
            if payload.arrival_before is not None and arrival_at > payload.arrival_before:
                continue
            train = build_train(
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
        return self._execute(
            "get_train_details",
            GetTrainDetailsOutput,
            lambda session, queried_at: self._get_train_details(session, payload, queried_at),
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
        stations_by_id: dict[uuid.UUID, StationInfo] = {
            station.id: station_info(station) for station in station_rows
        }
        train = build_train(
            service_row,
            stations_by_id=stations_by_id,
            passenger_count=1,
            queried_at=queried_at,
            seat_filter=None,
        )
        if train is None:
            raise ValueError("模拟车次缺少有效站点数据")
        stops = build_stops(service_row)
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
        return self._execute(
            "check_availability",
            CheckAvailabilityOutput,
            lambda session, queried_at: self._check_availability(
                session, payload, queried_at
            ),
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
            availability=evaluate_availability(inventory.remaining, payload.passenger_count),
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

    def find_trains_between(
        self,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        train_types: list[TrainType] | None = None,
        seat_types: list[SeatType] | None = None,
    ) -> list[Train]:
        """规划内部辅助查询：在绝对时间窗内返回标准化车次。

        这不是新增工具协议；仅复用现有查询与标准化模型，不向调用方暴露 ORM。
        """
        if isinstance(passenger_count, bool) or not 1 <= passenger_count <= 5:
            raise ValueError("passenger_count 必须是 1～5 的整数")
        start = to_utc(departure_from)
        end = to_utc(departure_to)
        if end <= start:
            return []
        queried_at = self._now()
        with self._database.session() as session:
            station_rows = list(
                session.scalars(select(Station).order_by(Station.city, Station.station_code))
            )
            stations = [station_info(station) for station in station_rows]
            stations_by_id: dict[uuid.UUID, StationInfo] = {
                info.id: info for info in stations
            }
            origin_matches = resolve_location_matches(stations, origin)
            destination_matches = resolve_location_matches(stations, destination)
            if len(origin_matches) != 1 or len(destination_matches) != 1:
                raise ValueError("规划查询地点无法唯一解析")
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
            statement = (
                select(SimulatedService)
                .options(selectinload(SimulatedService.inventory_rows))
                .where(
                    SimulatedService.origin_station_id.in_(origin_ids),
                    SimulatedService.destination_station_id.in_(destination_ids),
                    SimulatedService.departure_at >= start,
                    SimulatedService.departure_at < end,
                )
            )
            services = list(session.scalars(statement))
            train_type_filter = set(train_types) if train_types else None
            seat_filter = set(seat_types) if seat_types else None
            trains: list[Train] = []
            for service in services:
                train_type = train_type_from_number(service.train_number)
                if train_type_filter is not None and train_type not in train_type_filter:
                    continue
                train = build_train(
                    service,
                    stations_by_id=stations_by_id,
                    passenger_count=passenger_count,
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
            return trains


__all__ = [
    "Clock",
    "RailwayQueryService",
    "SessionProvider",
    "resolve_location_matches",
    "utc_now",
]
