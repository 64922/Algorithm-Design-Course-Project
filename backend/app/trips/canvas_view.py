"""由持久化计划与在线/本地经停只读重建画布的共享领域辅助（REST 与工具共用）。"""

from __future__ import annotations

import uuid

from app.planning.canvas import CanvasData, StopsLookup, build_canvas
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
from app.railway.schemas import TrainStop
from app.railway.service import RailwayQueryService
from app.trips.schemas import TripPlan


def plan_source(plan: TripPlan) -> DataSource:
    sources = {leg.source for segment in plan.segments for leg in segment.legs}
    if DataSource.ONLINE_JISU in sources:
        return DataSource.ONLINE_JISU
    if sources:
        return next(iter(sources))
    return SOURCE_LOCAL_SIMULATED


def stops_lookup(railway: RailwayQueryService, source: DataSource) -> StopsLookup:
    def lookup(candidate_id: uuid.UUID) -> list[TrainStop] | None:
        return railway.stops_for([candidate_id], source=source).get(candidate_id)

    return lookup


def trip_canvas(plan: TripPlan, railway: RailwayQueryService) -> CanvasData:
    """调用方不得在 SQLite 写事务内调用：在线经停查询可能访问网络。"""

    source = plan_source(plan)
    return build_canvas(
        plan,
        planning=None,
        result_set_id=None,
        stops_lookup=stops_lookup(railway, source),
    )


__all__ = ["plan_source", "stops_lookup", "trip_canvas"]
