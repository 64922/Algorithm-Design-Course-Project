"""确认执行前的外部复核协议与在线只读复核适配器。

复核在打开短写事务之前完成；在线复核只调用只读查询，绝不修改在线或本地库存。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from app.railway.enums import AvailabilityStatus, DataSource, SeatType
from app.railway.schemas import CheckAvailabilityInput
from app.railway.service import RailwayQueryService
from app.tool_contract import ToolStatus


@dataclass(frozen=True)
class OnlineReviewLeg:
    candidate_id: uuid.UUID
    seat_type: SeatType
    train_number: str
    origin_station_name: str
    destination_station_name: str
    departure_at: datetime
    expected_price_fen: int


@dataclass(frozen=True)
class OnlineReviewRequest:
    operation_id: uuid.UUID
    passenger_count: int
    legs: tuple[OnlineReviewLeg, ...]


@dataclass(frozen=True)
class OnlineReviewResult:
    ok: bool
    message: str
    reason_code: str | None = None


OnlineReviewFn = Callable[[OnlineReviewRequest], OnlineReviewResult]


def build_default_online_review(
    railway: RailwayQueryService | None,
) -> OnlineReviewFn:
    """基于既有只读铁路查询门面做在线复核；不写库存、不创建外部订单。"""

    def review(request: OnlineReviewRequest) -> OnlineReviewResult:
        if railway is None or not railway.online_configured:
            return OnlineReviewResult(
                ok=False,
                reason_code="ONLINE_RECHECK_UNAVAILABLE",
                message="在线来源报价需要只读复核，但当前在线查询不可用，请重新查询并报价",
            )
        for leg in request.legs:
            output = railway.check_availability(
                CheckAvailabilityInput(
                    candidate_id=leg.candidate_id,
                    seat_type=leg.seat_type,
                    passenger_count=request.passenger_count,
                ),
                source=DataSource.ONLINE_JISU,
            )
            if output.status is not ToolStatus.SUCCESS or output.data is None:
                error_code = output.error.code if output.error is not None else "NO_RESULT"
                return OnlineReviewResult(
                    ok=False,
                    reason_code=f"ONLINE_RECHECK_FAILED:{error_code}",
                    message="在线来源只读复核未通过，请重新查询报价并再次确认",
                )
            data = output.data
            if (
                data.source is not DataSource.ONLINE_JISU
                or data.price_fen is None
                or data.price_fen != leg.expected_price_fen
                or data.remaining is None
                or data.remaining < request.passenger_count
                or data.availability is not AvailabilityStatus.AVAILABLE
            ):
                return OnlineReviewResult(
                    ok=False,
                    reason_code="ONLINE_CONDITIONS_CHANGED",
                    message="在线车次价格或余票已变化，请重新报价并再次确认",
                )
        return OnlineReviewResult(ok=True, message="在线来源只读复核通过")

    return review


__all__ = [
    "OnlineReviewFn",
    "OnlineReviewLeg",
    "OnlineReviewRequest",
    "OnlineReviewResult",
    "build_default_online_review",
]
