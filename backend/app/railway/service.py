"""铁路只读查询服务门面：按有效来源分发到本地模拟或在线极速数据实现。

两种实现共用同一标准化查询契约、结果信封与脱敏错误；默认（无在线凭据或未指定
来源）保持本地模拟行为不变。本模块不新增表或执行路径。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime

from sqlalchemy import select

from app.core.config import Settings
from app.core.time import utc_now
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource, SeatType, ToolStatus, TrainType
from app.railway.local_service import (
    Clock,
    LocalRailwayQueryService,
    SessionProvider,
)
from app.railway.locations import resolve_location_matches
from app.railway.models import SimulatedService
from app.railway.online_client import JisuOnlineClient
from app.railway.online_errors import (
    OnlineFailureCallback,
    OnlineRailwayError,
    not_configured_error,
)
from app.railway.online_gateway import CancelCheck, OnlineRailwayGateway
from app.railway.online_service import OnlineRailwayService
from app.railway.queries import build_stops
from app.railway.schemas import (
    CheckAvailabilityInput,
    CheckAvailabilityOutput,
    GetTrainDetailsInput,
    GetTrainDetailsOutput,
    ResolveStationInput,
    ResolveStationOutput,
    SearchTrainsInput,
    SearchTrainsOutput,
    Train,
    TrainStop,
)
from app.tool_contract import error_result

logger = logging.getLogger("railmind.railway")


def build_default_online_client(settings: Settings) -> JisuOnlineClient | None:
    """有后端铁路凭据时构造官方极速客户端；无凭据返回 None（在线能力明确不可用）。"""

    if settings.railway_api_key is None:
        return None
    return JisuOnlineClient(
        appkey=settings.railway_api_key,
        base_url=settings.railway_jisu_base_url,
        timeout_seconds=settings.railway_timeout_seconds,
    )


def _coerce_source(source: DataSource | str | None) -> DataSource:
    if source is None:
        return SOURCE_LOCAL_SIMULATED
    if isinstance(source, DataSource):
        return source
    return DataSource(source)


def _notify(callback: OnlineFailureCallback | None, error: OnlineRailwayError) -> None:
    if callback is not None:
        callback(error)


class RailwayQueryService:
    """绑定只读查询所用数据库、时钟与可选在线客户端的铁路工具服务。

    工具方法只接收 Pydantic 输入模型；会话、授权与执行上下文由服务端绑定，
    不从模型参数传入。来源选择通过显式关键字参数传入（默认本地模拟）。
    """

    def __init__(
        self,
        database: SessionProvider,
        *,
        clock: Callable[[], datetime] = utc_now,
        online_client: JisuOnlineClient | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._database = database
        self._clock = clock
        self._local = LocalRailwayQueryService(database, clock=clock)
        resolved_client = online_client
        if resolved_client is None and settings is not None:
            resolved_client = build_default_online_client(settings)
        self.online_configured = resolved_client is not None
        self._online_service: OnlineRailwayService | None = None
        if resolved_client is not None:
            gateway = OnlineRailwayGateway(resolved_client, clock=clock)
            self._online_service = OnlineRailwayService(
                database, gateway=gateway, clock=clock
            )

    def resolve_station(self, payload: ResolveStationInput) -> ResolveStationOutput:
        # 极速数据无独立站点接口：始终使用本地 12 城 32 站目录。
        return self._local.resolve_station(payload)

    def search_trains(
        self,
        payload: SearchTrainsInput,
        *,
        source: DataSource | str | None = None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> SearchTrainsOutput:
        if _coerce_source(source) is not DataSource.ONLINE_JISU:
            return self._local.search_trains(payload)
        if self._online_service is None:
            error = not_configured_error()
            _notify(on_online_error, error)
            return error_result(
                SearchTrainsOutput,
                ToolStatus.UNAVAILABLE,
                error.code,
                error.message,
                error.retryable,
            )
        return self._online_service.search_trains(
            payload, cancel_check=cancel_check, on_online_error=on_online_error
        )

    def get_train_details(
        self,
        payload: GetTrainDetailsInput,
        *,
        source: DataSource | str | None = None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> GetTrainDetailsOutput:
        if _coerce_source(source) is not DataSource.ONLINE_JISU:
            return self._local.get_train_details(payload)
        if self._online_service is None:
            error = not_configured_error()
            _notify(on_online_error, error)
            return error_result(
                GetTrainDetailsOutput,
                ToolStatus.UNAVAILABLE,
                error.code,
                error.message,
                error.retryable,
            )
        return self._online_service.get_train_details(
            payload, cancel_check=cancel_check, on_online_error=on_online_error
        )

    def check_availability(
        self,
        payload: CheckAvailabilityInput,
        *,
        source: DataSource | str | None = None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> CheckAvailabilityOutput:
        if _coerce_source(source) is not DataSource.ONLINE_JISU:
            return self._local.check_availability(payload)
        if self._online_service is None:
            error = not_configured_error()
            _notify(on_online_error, error)
            return error_result(
                CheckAvailabilityOutput,
                ToolStatus.UNAVAILABLE,
                error.code,
                error.message,
                error.retryable,
            )
        return self._online_service.check_availability(
            payload, cancel_check=cancel_check, on_online_error=on_online_error
        )

    def stops_for(
        self,
        candidate_ids: Iterable[uuid.UUID],
        *,
        source: DataSource | str | None = None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> dict[uuid.UUID, list[TrainStop] | None]:
        """按候选车次 ID 批量读取经停站；在线候选走 /train/line，缺失保持 null。"""
        ids = list(set(candidate_ids))
        if not ids:
            return {}
        if _coerce_source(source) is DataSource.ONLINE_JISU:
            result: dict[uuid.UUID, list[TrainStop] | None] = {}
            missing_local: list[uuid.UUID] = []
            for candidate_id in ids:
                stops = None
                if self._online_service is not None:
                    stops = self._online_service.stops_for(
                        candidate_id,
                        cancel_check=cancel_check,
                        on_online_error=on_online_error,
                    )
                if stops is not None:
                    result[candidate_id] = stops
                else:
                    missing_local.append(candidate_id)
            if missing_local:
                # 修改后可能保留本地锁定区间：仅对确实存在的本地候选读取真实经停。
                local_result = self._local_stops(missing_local)
                for candidate_id in missing_local:
                    result[candidate_id] = local_result.get(candidate_id)
            return result
        return self._local_stops(ids)

    def _local_stops(
        self, ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, list[TrainStop] | None]:
        with self._database.session() as session:
            rows = list(
                session.scalars(
                    select(SimulatedService).where(SimulatedService.id.in_(ids))
                )
            )
        result: dict[uuid.UUID, list[TrainStop] | None] = {}
        for row in rows:
            try:
                result[row.id] = build_stops(row)
            except Exception as error:  # 损坏经停不伪造，按缺失处理
                logger.warning(
                    "railway stops degraded candidate=%s error=%s",
                    row.id,
                    type(error).__name__,
                )
                result[row.id] = None
        return result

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
        source: DataSource | str | None = None,
        cancel_check: CancelCheck | None = None,
        on_online_error: OnlineFailureCallback | None = None,
    ) -> list[Train]:
        """规划内部辅助查询：在绝对时间窗内返回标准化车次。"""

        if _coerce_source(source) is not DataSource.ONLINE_JISU:
            return self._local.find_trains_between(
                origin=origin,
                destination=destination,
                departure_from=departure_from,
                departure_to=departure_to,
                passenger_count=passenger_count,
                train_types=train_types,
                seat_types=seat_types,
            )
        if self._online_service is None:
            error = not_configured_error()
            _notify(on_online_error, error)
            raise error
        return self._online_service.find_trains_between(
            origin=origin,
            destination=destination,
            departure_from=departure_from,
            departure_to=departure_to,
            passenger_count=passenger_count,
            train_types=train_types,
            seat_types=seat_types,
            cancel_check=cancel_check,
            on_online_error=on_online_error,
        )


__all__ = [
    "Clock",
    "RailwayQueryService",
    "SessionProvider",
    "build_default_online_client",
    "resolve_location_matches",
    "utc_now",
]
