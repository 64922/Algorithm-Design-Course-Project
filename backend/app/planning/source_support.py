"""规划来源选择辅助：按有效来源调用查询服务并生成来源一致的范围/免责声明。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from app.planning.collection import TrainLookup
from app.planning.enums import CoverageMode
from app.railway.enums import (
    SOURCE_LOCAL_SIMULATED,
    DataSource,
    SeatType,
    TrainType,
)
from app.railway.online_errors import OnlineFailureCallback
from app.railway.schemas import Train
from app.railway.service import RailwayQueryService


class ScopedTrainLookup:
    """按本轮有效来源调用 RailwayQueryService；其他测试替身保持原调用协议。"""

    def __init__(
        self,
        base: TrainLookup,
        *,
        source: DataSource,
        cancel_check: Callable[[], bool] | None,
        on_online_error: OnlineFailureCallback | None,
    ) -> None:
        self._base = base
        self._source = source
        self._cancel_check = cancel_check
        self._on_online_error = on_online_error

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
        if isinstance(self._base, RailwayQueryService):
            return self._base.find_trains_between(
                origin=origin,
                destination=destination,
                departure_from=departure_from,
                departure_to=departure_to,
                passenger_count=passenger_count,
                train_types=train_types,
                seat_types=seat_types,
                source=self._source,
                cancel_check=self._cancel_check,
                on_online_error=self._on_online_error,
            )
        return self._base.find_trains_between(
            origin=origin,
            destination=destination,
            departure_from=departure_from,
            departure_to=departure_to,
            passenger_count=passenger_count,
            train_types=train_types,
            seat_types=seat_types,
        )


def coverage_note(
    mode: CoverageMode,
    queried_at: datetime,
    source: DataSource = SOURCE_LOCAL_SIMULATED,
) -> str:
    stamp = queried_at.isoformat()
    source_text = source.value
    if mode is CoverageMode.DIRECT_ONLY:
        return (
            f"已查范围：仅查直达；数据来源 {source_text}；"
            f"查询时间 {stamp}；未扩展中转站；"
            "有限覆盖不宣称全网最优，未覆盖路线不做不可行断言。"
        )
    return (
        "已查范围：先查直达，按需对允许换乘的段检查本地关系最多 3 个中转站、"
        "每段最多一次同站换乘（默认等待 30～180 分钟，已核实更严站规优先）；"
        f"数据来源 {source_text}；查询时间 {stamp}；"
        "有限覆盖不宣称全网最优，未覆盖路线不做不可行断言。"
    )


def planning_disclaimer(source: DataSource) -> str:
    if source is SOURCE_LOCAL_SIMULATED:
        return (
            "结果仅基于已查范围与 LOCAL_SIMULATED 本地模拟数据，"
            "不代表实时余票或开行承诺；未覆盖路线不做不可行断言，不宣称全网最优。"
        )
    return (
        f"结果仅基于已查范围与 {source.value} 在线查询数据，"
        "不代表实时余票或开行承诺；未覆盖路线不做不可行断言，不宣称全网最优。"
    )


__all__ = ["ScopedTrainLookup", "coverage_note", "planning_disclaimer"]
