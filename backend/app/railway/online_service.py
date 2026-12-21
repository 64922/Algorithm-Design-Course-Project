"""在线铁路工具服务：沿用本地标准化查询契约与错误信封，按来源调用网关。"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date, datetime, timedelta
from typing import Protocol, TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.time import SHANGHAI_TZ, to_utc, utc_now
from app.railway.enums import (
    SOURCE_ONLINE_JISU,
    LocationKind,
    SeatType,
    ToolStatus,
    TrainType,
)
from app.railway.locations import resolve_location_matches
from app.railway.models import Station
from app.railway.online_errors import (
    OnlineFailureCallback,
    OnlineRailwayError,
    is_cancelled,
    is_no_data,
    status_for_error,
)
from app.railway.online_gateway import CancelCheck, OnlineRailwayGateway
from app.railway.queries import station_info
from app.railway.schemas import (
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTrainDetailsInput,
    GetTrainDetailsOutput,
    LocationMatch,
    SearchTrainsData,
    SearchTrainsInput,
    SearchTrainsOutput,
    StationInfo,
    ToolError,
    Train,
    TrainDetailsData,
    TrainStop,
)
from app.tool_contract import error_result_from

logger = logging.getLogger("railmind.railway")

Clock = Callable[[], datetime]
OutputT = TypeVar("OutputT", bound=BaseModel)


class SessionProvider(Protocol):
    def session(self) -> AbstractContextManager[Session]: ...


def _cache_miss_error() -> ToolError:
    return ToolError(
        code="ONLINE_CACHE_MISS",
        message="在线车次缓存不存在或已过期，请重新查询车次",
        retryable=True,
    )


def _directory_unavailable() -> ToolError:
    return ToolError(
        code="DATA_SOURCE_UNAVAILABLE",
        message="本地站点目录暂不可用，请稍后重试",
        retryable=True,
    )


def _query_failed() -> ToolError:
    return ToolError(
        code="QUERY_FAILED",
        message="铁路查询处理失败，请稍后重试",
        retryable=False,
    )


def _notify(
    callback: OnlineFailureCallback | None, error: OnlineRailwayError
) -> None:
    if callback is not None and not is_no_data(error) and not is_cancelled(error):
        callback(error)


class OnlineRailwayService:
    def __init__(
        self,
        database: SessionProvider,
        *,
        gateway: OnlineRailwayGateway,
        clock: Clock = utc_now,
    ) -> None:
        self._database = database
        self._gateway = gateway
        self._clock = clock

    def _now(self) -> datetime:
        return to_utc(self._clock())

    def _load_stations(self) -> list[StationInfo]:
        with self._database.session() as session:
            rows = list(
                session.scalars(select(Station).order_by(Station.city, Station.station_code))
            )
        return [station_info(row) for row in rows]

    @staticmethod
    def _api_location_text(match: LocationMatch) -> str:
        if match.kind is LocationKind.CITY:
            return match.city
        if match.station is None:
            raise ValueError("车站匹配缺少站点信息")
        return match.station.name

    @staticmethod
    def _online_error_output(
        output_type: type[OutputT], operation: str, error: OnlineRailwayError
    ) -> OutputT:
        logger.warning(
            "railway online tool %s failed: %s", operation, error.category
        )
        status = ToolStatus(status_for_error(error))
        return error_result_from(
            output_type,
            status,
            ToolError(
                code=error.code,
                message=error.message,
                retryable=error.retryable,
            ),
        )

    def _database_failure(
        self, output_type: type[OutputT], operation: str, error: Exception
    ) -> OutputT:
        if isinstance(error, SQLAlchemyError):
            logger.warning(
                "railway tool %s unavailable: %s", operation, type(error).__name__
            )
            return error_result_from(
                output_type, ToolStatus.UNAVAILABLE, _directory_unavailable()
            )
        logger.error("railway tool %s failed: %s", operation, type(error).__name__)
        return error_result_from(output_type, ToolStatus.FAILED, _query_failed())

    def search_trains(
        self,
        payload: SearchTrainsInput,
        *,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> SearchTrainsOutput:
        queried_at = self._now()
        try:
            stations = self._load_stations()
        except Exception as error:
            return self._database_failure(SearchTrainsOutput, "search_trains", error)
        origin_matches = resolve_location_matches(stations, payload.origin)
        destination_matches = resolve_location_matches(stations, payload.destination)
        missing_fields: list[str] = []
        location_candidates: list[LocationMatch] = []
        if len(origin_matches) > 1:
            missing_fields.append("origin")
            location_candidates.extend(origin_matches)
        if len(destination_matches) > 1:
            missing_fields.append("destination")
            location_candidates.extend(destination_matches)

        def _data(items: list[Train]) -> SearchTrainsData:
            return SearchTrainsData(
                departure_date=payload.departure_date.isoformat(),
                passenger_count=payload.passenger_count,
                items=items,
                location_candidates=location_candidates,
                source=SOURCE_ONLINE_JISU,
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
        try:
            trains = self._gateway.search(
                query_start=self._api_location_text(origin_matches[0]),
                query_end=self._api_location_text(destination_matches[0]),
                date_text=payload.departure_date.isoformat(),
                passenger_count=payload.passenger_count,
                stations=stations,
                cancel_check=cancel_check,
            )
        except OnlineRailwayError as error:
            _notify(on_online_error, error)
            return self._online_error_output(SearchTrainsOutput, "search_trains", error)
        except Exception as error:
            return self._database_failure(SearchTrainsOutput, "search_trains", error)

        train_type_filter = set(payload.train_types) if payload.train_types else None
        seat_filter = set(payload.seat_types) if payload.seat_types else None
        filtered: list[Train] = []
        for train in trains:
            if train_type_filter is not None and train.train_type not in train_type_filter:
                continue
            if payload.departure_after is not None and train.departure_at < payload.departure_after:
                continue
            if payload.arrival_before is not None and train.arrival_at > payload.arrival_before:
                continue
            if seat_filter is not None:
                matching_seats = [
                    seat for seat in train.seats if seat.seat_type in seat_filter
                ]
                if not matching_seats:
                    continue
                train = train.model_copy(update={"seats": matching_seats})
            filtered.append(train)
        filtered.sort(
            key=lambda item: (
                item.departure_at,
                item.train_number,
                str(item.candidate_id),
            )
        )
        if not filtered:
            return SearchTrainsOutput(
                status=ToolStatus.NO_RESULT,
                data=_data([]),
                error=None,
                missing_fields=[],
                degraded=False,
            )
        return SearchTrainsOutput(
            status=ToolStatus.SUCCESS,
            data=_data(filtered),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def get_train_details(
        self,
        payload: GetTrainDetailsInput,
        *,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> GetTrainDetailsOutput:
        try:
            result = self._gateway.details(payload.candidate_id, cancel_check=cancel_check)
        except OnlineRailwayError as error:
            _notify(on_online_error, error)
            return self._online_error_output(
                GetTrainDetailsOutput, "get_train_details", error
            )
        except Exception as error:
            return self._database_failure(
                GetTrainDetailsOutput, "get_train_details", error
            )
        if result is None:
            return GetTrainDetailsOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=_cache_miss_error(),
                missing_fields=[],
                degraded=False,
            )
        train, stops = result
        return GetTrainDetailsOutput(
            status=ToolStatus.SUCCESS,
            data=TrainDetailsData(
                train=train,
                stops=stops,
                source=SOURCE_ONLINE_JISU,
                queried_at=train.queried_at,
            ),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def check_availability(
        self,
        payload: CheckAvailabilityInput,
        *,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> CheckAvailabilityOutput:
        if not self._gateway.is_cached(payload.candidate_id):
            return CheckAvailabilityOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=_cache_miss_error(),
                missing_fields=[],
                degraded=False,
            )
        try:
            data = self._gateway.check_availability(
                payload.candidate_id,
                payload.seat_type,
                payload.passenger_count,
                cancel_check=cancel_check,
            )
        except OnlineRailwayError as error:
            _notify(on_online_error, error)
            return self._online_error_output(
                CheckAvailabilityOutput, "check_availability", error
            )
        except Exception as error:
            return self._database_failure(
                CheckAvailabilityOutput, "check_availability", error
            )
        if data is None:
            return CheckAvailabilityOutput(
                status=ToolStatus.NO_RESULT,
                data=None,
                error=None,
                missing_fields=[],
                degraded=False,
            )
        return CheckAvailabilityOutput(
            status=ToolStatus.SUCCESS,
            data=data,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def stops_for(
        self,
        candidate_id: uuid.UUID,
        *,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> list[TrainStop] | None:
        """按候选车次 ID 读取在线经停；失败/缺失返回 None，不编造。"""

        try:
            return self._gateway.stops(candidate_id, cancel_check=cancel_check)
        except OnlineRailwayError as error:
            _notify(on_online_error, error)
            logger.warning(
                "railway online stops failed: %s", error.category
            )
            return None
        except Exception as error:
            logger.warning(
                "railway online stops failed: %s", type(error).__name__
            )
            return None

    def find_trains_between(
        self,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        train_types: list[TrainType] | None,
        seat_types: list[SeatType] | None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> list[Train]:
        if isinstance(passenger_count, bool) or not 1 <= passenger_count <= 5:
            raise ValueError("passenger_count 必须是 1～5 的整数")
        start = to_utc(departure_from)
        end = to_utc(departure_to)
        if end <= start:
            return []
        stations = self._load_stations()
        origin_matches = resolve_location_matches(stations, origin)
        destination_matches = resolve_location_matches(stations, destination)
        if len(origin_matches) != 1 or len(destination_matches) != 1:
            raise ValueError("规划查询地点无法唯一解析")
        query_start = self._api_location_text(origin_matches[0])
        query_end = self._api_location_text(destination_matches[0])
        local_start = start.astimezone(SHANGHAI_TZ)
        local_end = end.astimezone(SHANGHAI_TZ)
        dates: list[date] = []
        cursor = local_start.date()
        last_date = (local_end - timedelta(microseconds=1)).date()
        while cursor <= last_date:
            dates.append(cursor)
            cursor += timedelta(days=1)
        if len(dates) > 3:
            window_error = OnlineRailwayError(
                code="RAILWAY_INVALID_REQUEST",
                category="INVALID_PARAMS",
                retryable=False,
                message="在线铁路规划查询时间窗超过 3 天上限",
            )
            _notify(on_online_error, window_error)
            raise window_error
        train_type_filter = set(train_types) if train_types else None
        seat_filter = set(seat_types) if seat_types else None
        collected: dict[str, Train] = {}
        for day in dates:
            try:
                trains = self._gateway.search(
                    query_start=query_start,
                    query_end=query_end,
                    date_text=day.isoformat(),
                    passenger_count=passenger_count,
                    stations=stations,
                    cancel_check=cancel_check,
                )
            except OnlineRailwayError as error:
                _notify(on_online_error, error)
                raise
            for train in trains:
                if train.departure_at < start or train.departure_at >= end:
                    continue
                if train_type_filter is not None and train.train_type not in train_type_filter:
                    continue
                if seat_filter is not None:
                    matching_seats = [
                        seat for seat in train.seats if seat.seat_type in seat_filter
                    ]
                    if not matching_seats:
                        continue
                    train = train.model_copy(update={"seats": matching_seats})
                collected[str(train.candidate_id)] = train
        ordered = list(collected.values())
        ordered.sort(
            key=lambda item: (
                item.departure_at,
                item.train_number,
                str(item.candidate_id),
            )
        )
        return ordered


__all__ = ["Clock", "OnlineRailwayService", "SessionProvider"]
