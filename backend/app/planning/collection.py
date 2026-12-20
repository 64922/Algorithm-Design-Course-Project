from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol

from app.core.time import SHANGHAI_TZ
from app.planning.conversion import leg_from_train
from app.planning.enums import GapSeverity, IssueCode
from app.planning.schemas import SearchGap, TransferHubScope
from app.planning.transfer import (
    LocalTransferRelation,
    StationTransferPolicy,
    TransferHub,
)
from app.railway.enums import LocationKind, SeatType, TrainType
from app.railway.schemas import Train
from app.trips.schemas import PlanLeg, PlanSegment, SegmentConstraints, SegmentLocation

logger = logging.getLogger("railmind.planning")


class TrainLookup(Protocol):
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
    ) -> list[Train]: ...


@dataclass
class LookupOutcome:
    trains: list[Train]
    failed: bool


@dataclass
class DirectCollection:
    options: list[list[PlanLeg]]
    train_count: int
    lookup_failed: bool


@dataclass
class LookupCache:
    """单次 plan_trip 执行内的查询结果缓存（含失败结果），不跨请求复用。"""

    outcomes: dict[tuple[str, str, datetime, datetime, int], LookupOutcome] = field(
        default_factory=dict
    )


def day_window(value: date) -> tuple[datetime, datetime]:
    local_start = datetime.combine(value, time.min, tzinfo=SHANGHAI_TZ)
    local_end = local_start + timedelta(days=1)
    return local_start.astimezone(UTC), local_end.astimezone(UTC)


def location_query(location: SegmentLocation) -> str:
    if location.kind is LocationKind.CITY:
        return location.city
    if location.station_code is None:
        raise ValueError("指定车站地点缺少 station_code")
    return location.station_code


class CandidateCollector:
    """按约束过滤车次/席别，收集直达与本地中转站候选区间。"""

    def __init__(
        self,
        railway: TrainLookup,
        policy: StationTransferPolicy,
        relation: LocalTransferRelation,
    ) -> None:
        self._railway = railway
        self._policy = policy
        self._relation = relation

    def hubs_for(self, segment: PlanSegment) -> list[TransferHub]:
        return self._relation.candidates(segment.origin, segment.destination)

    def _safe_lookup(
        self,
        operation: str,
        *,
        origin: str,
        destination: str,
        departure_from: datetime,
        departure_to: datetime,
        passenger_count: int,
        cache: LookupCache | None = None,
    ) -> LookupOutcome:
        key = (origin, destination, departure_from, departure_to, passenger_count)
        if cache is not None and key in cache.outcomes:
            return cache.outcomes[key]
        try:
            trains = self._railway.find_trains_between(
                origin=origin,
                destination=destination,
                departure_from=departure_from,
                departure_to=departure_to,
                passenger_count=passenger_count,
            )
            outcome = LookupOutcome(trains=trains, failed=False)
        except Exception as error:  # 查询边界统一降级，不泄露异常详情或参数
            logger.warning("planning lookup %s failed: %s", operation, type(error).__name__)
            outcome = LookupOutcome(trains=[], failed=True)
        if cache is not None:
            cache.outcomes[key] = outcome
        return outcome

    @staticmethod
    def legs_for_train(
        train: Train,
        constraints: SegmentConstraints,
        position: int,
    ) -> list[PlanLeg]:
        allowed_types = set(constraints.train_types or [])
        if allowed_types and train.train_type not in allowed_types:
            return []
        allowed_seats = set(constraints.seat_types or [])
        offers = [
            offer
            for offer in train.seats
            if not allowed_seats or offer.seat_type in allowed_seats
        ]
        return [leg_from_train(train, offer, position) for offer in offers]

    def collect_direct(
        self,
        segment: PlanSegment,
        passenger_count: int,
        gaps: list[SearchGap],
        *,
        cache: LookupCache | None = None,
    ) -> DirectCollection:
        day_start, day_end = day_window(segment.constraints.departure_date)
        outcome = self._safe_lookup(
            "direct",
            origin=location_query(segment.origin),
            destination=location_query(segment.destination),
            departure_from=day_start,
            departure_to=day_end,
            passenger_count=passenger_count,
            cache=cache,
        )
        if outcome.failed:
            gaps.append(
                SearchGap(
                    code=IssueCode.DATA_UNAVAILABLE,
                    severity=GapSeverity.UNVERIFIED,
                    message=(
                        f"行程段 {segment.position} 直达查询失败或数据不可用，"
                        "待核实（不判为无票）"
                    ),
                    segment_position=segment.position,
                )
            )
        options: list[list[PlanLeg]] = []
        for train in outcome.trains:
            for leg in self.legs_for_train(train, segment.constraints, 1):
                options.append([leg])
        return DirectCollection(
            options=options,
            train_count=len(outcome.trains),
            lookup_failed=outcome.failed,
        )

    def collect_transfer(
        self,
        segment: PlanSegment,
        hubs: list[TransferHub],
        passenger_count: int,
        gaps: list[SearchGap],
        *,
        cache: LookupCache | None = None,
    ) -> tuple[list[list[PlanLeg]], list[TransferHubScope]]:
        day_start, day_end = day_window(segment.constraints.departure_date)
        origin_text = location_query(segment.origin)
        destination_text = location_query(segment.destination)
        options: list[list[PlanLeg]] = []
        hub_scopes: list[TransferHubScope] = []
        for hub in hubs:
            hub_scope = TransferHubScope(
                station_code=hub.station_code,
                station_name=hub.station_name,
                city=hub.city,
            )
            inbound = self._safe_lookup(
                "transfer_inbound",
                origin=origin_text,
                destination=hub.station_code,
                departure_from=day_start,
                departure_to=day_end,
                passenger_count=passenger_count,
                cache=cache,
            )
            hub_scope.inbound_train_count = len(inbound.trains)
            if inbound.failed:
                hub_scope.lookup_failed = True
                gaps.append(
                    SearchGap(
                        code=IssueCode.DATA_UNAVAILABLE,
                        severity=GapSeverity.UNVERIFIED,
                        message=(
                            f"行程段 {segment.position} 中转站 {hub.station_code} "
                            "前段查询失败或数据不可用，待核实（不判为无票）"
                        ),
                        segment_position=segment.position,
                        station_code=hub.station_code,
                    )
                )
                hub_scopes.append(hub_scope)
                continue
            if not inbound.trains:
                hub_scopes.append(hub_scope)
                continue
            window = self._policy.window_for(hub.station_code)
            max_arrival = max(train.arrival_at for train in inbound.trains)
            outbound_to = max(
                day_start + timedelta(days=2),
                max_arrival + timedelta(minutes=window.max_minutes, seconds=1),
            )
            outbound = self._safe_lookup(
                "transfer_outbound",
                origin=hub.station_code,
                destination=destination_text,
                departure_from=day_start,
                departure_to=outbound_to,
                passenger_count=passenger_count,
                cache=cache,
            )
            hub_scope.outbound_train_count = len(outbound.trains)
            if outbound.failed:
                hub_scope.lookup_failed = True
                gaps.append(
                    SearchGap(
                        code=IssueCode.DATA_UNAVAILABLE,
                        severity=GapSeverity.UNVERIFIED,
                        message=(
                            f"行程段 {segment.position} 中转站 {hub.station_code} "
                            "后段查询失败或数据不可用，待核实（不判为无票）"
                        ),
                        segment_position=segment.position,
                        station_code=hub.station_code,
                    )
                )
                hub_scopes.append(hub_scope)
                continue
            option_count = 0
            for inbound_train in inbound.trains:
                inbound_legs = self.legs_for_train(inbound_train, segment.constraints, 1)
                if not inbound_legs:
                    continue
                for outbound_train in outbound.trains:
                    outbound_legs = self.legs_for_train(
                        outbound_train, segment.constraints, 2
                    )
                    if not outbound_legs:
                        continue
                    for first_leg in inbound_legs:
                        for second_leg in outbound_legs:
                            options.append([first_leg, second_leg])
                            option_count += 1
            hub_scope.transfer_option_count = option_count
            hub_scopes.append(hub_scope)
        return options, hub_scopes


__all__ = [
    "CandidateCollector",
    "DirectCollection",
    "LookupCache",
    "LookupOutcome",
    "TrainLookup",
    "day_window",
    "location_query",
]
