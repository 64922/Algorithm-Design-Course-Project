from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from app.planning.enums import IssueCode
from app.railway.catalog import STATIONS
from app.railway.enums import LocationKind
from app.railway.schedules import SCHEDULES
from app.trips.schemas import PlanLeg, SegmentLocation

DEFAULT_MIN_TRANSFER_MINUTES = 30
DEFAULT_MAX_TRANSFER_MINUTES = 180
MAX_TRANSFER_HUBS = 3


@dataclass(frozen=True)
class TransferWindow:
    min_minutes: int
    max_minutes: int


@dataclass(frozen=True)
class StationTransferRule:
    station_code: str
    min_minutes: int
    max_minutes: int
    verified: bool = True
    description: str = ""

    def __post_init__(self) -> None:
        normalized = self.station_code.strip().upper()
        if not normalized:
            raise ValueError("站规 station_code 不能为空")
        object.__setattr__(self, "station_code", normalized)
        if isinstance(self.min_minutes, bool) or isinstance(self.max_minutes, bool):
            raise ValueError("站规等待分钟必须是整数")
        if self.min_minutes < 0 or self.max_minutes < 0:
            raise ValueError("站规等待分钟不能为负")
        if self.min_minutes > self.max_minutes:
            raise ValueError("站规最小等待分钟不能大于最大等待分钟")


class StationTransferPolicy:
    """默认 30～180 分钟（含端点）；已核实且更严格的车站限制取交集优先。"""

    def __init__(
        self,
        *,
        default_min_minutes: int = DEFAULT_MIN_TRANSFER_MINUTES,
        default_max_minutes: int = DEFAULT_MAX_TRANSFER_MINUTES,
        station_rules: Iterable[StationTransferRule] = (),
    ) -> None:
        if isinstance(default_min_minutes, bool) or isinstance(default_max_minutes, bool):
            raise ValueError("默认换乘等待分钟必须是整数")
        if default_min_minutes < 0 or default_max_minutes < 0:
            raise ValueError("默认换乘等待分钟不能为负")
        if default_min_minutes > default_max_minutes:
            raise ValueError("默认最小换乘等待分钟不能大于最大等待分钟")
        self._default = TransferWindow(
            min_minutes=default_min_minutes,
            max_minutes=default_max_minutes,
        )
        self._windows: dict[str, TransferWindow] = {}
        for rule in station_rules:
            if rule.station_code in self._windows:
                raise ValueError(f"车站 {rule.station_code} 存在重复站规")
            if not rule.verified:
                continue
            effective_min = max(default_min_minutes, rule.min_minutes)
            effective_max = min(default_max_minutes, rule.max_minutes)
            if effective_min > effective_max:
                raise ValueError(
                    f"车站 {rule.station_code} 站规窗口与默认换乘策略无交集"
                )
            self._windows[rule.station_code] = TransferWindow(
                min_minutes=effective_min,
                max_minutes=effective_max,
            )

    @property
    def default_window(self) -> TransferWindow:
        return self._default

    def window_for(self, station_code: str) -> TransferWindow:
        return self._windows.get(station_code.strip().upper(), self._default)


@dataclass(frozen=True)
class TransferCheck:
    ok: bool
    code: IssueCode | None
    message: str | None
    wait_minutes: int | None
    window: TransferWindow | None


def check_transfer_pair(
    inbound: PlanLeg,
    outbound: PlanLeg,
    policy: StationTransferPolicy,
) -> TransferCheck:
    inbound_station = inbound.service_snapshot.destination_station
    outbound_station = outbound.service_snapshot.origin_station
    if inbound_station.station_code != outbound_station.station_code:
        return TransferCheck(
            ok=False,
            code=IssueCode.TRANSFER_STATION_MISMATCH,
            message=(
                f"换乘必须为同一车站：前一区间到达 {inbound_station.station_code}"
                f"（{inbound_station.name}），后一区间出发 "
                f"{outbound_station.station_code}（{outbound_station.name}）；"
                "同城异站不算同站换乘"
            ),
            wait_minutes=None,
            window=None,
        )
    arrival: datetime = inbound.service_snapshot.arrival_at
    departure: datetime = outbound.service_snapshot.departure_at
    station_code = inbound_station.station_code
    window = policy.window_for(station_code)
    if departure < arrival:
        return TransferCheck(
            ok=False,
            code=IssueCode.INVALID_TIME_ORDER,
            message=(
                f"换乘时间顺序非法：后一区间出发早于前一区间到达（车站 {station_code}）"
            ),
            wait_minutes=None,
            window=window,
        )
    wait_seconds = int((departure - arrival).total_seconds())
    wait_minutes = wait_seconds // 60
    if wait_seconds < window.min_minutes * 60:
        return TransferCheck(
            ok=False,
            code=IssueCode.TRANSFER_WAIT_TOO_SHORT,
            message=(
                f"换乘等待 {wait_minutes} 分钟不足最小 {window.min_minutes} 分钟"
                f"（车站 {station_code}）"
            ),
            wait_minutes=wait_minutes,
            window=window,
        )
    if wait_seconds > window.max_minutes * 60:
        return TransferCheck(
            ok=False,
            code=IssueCode.TRANSFER_WAIT_TOO_LONG,
            message=(
                f"换乘等待 {wait_minutes} 分钟超过最大 {window.max_minutes} 分钟"
                f"（车站 {station_code}）"
            ),
            wait_minutes=wait_minutes,
            window=window,
        )
    return TransferCheck(
        ok=True,
        code=None,
        message=None,
        wait_minutes=wait_minutes,
        window=window,
    )


@dataclass(frozen=True)
class TransferHub:
    station_code: str
    station_name: str
    city: str


class LocalTransferRelation:
    """基于本地车次计划起讫边的确定性中转站关系，最多返回 3 个候选。"""

    def __init__(
        self,
        *,
        edges: Iterable[tuple[str, str]] | None = None,
        stations: Mapping[str, tuple[str, str]] | None = None,
        max_hubs: int = MAX_TRANSFER_HUBS,
    ) -> None:
        if max_hubs < 1:
            raise ValueError("max_hubs 至少为 1")
        self._max_hubs = min(max_hubs, MAX_TRANSFER_HUBS)
        if stations is None:
            self._stations: dict[str, tuple[str, str]] = {
                code: (name, city) for code, name, city in STATIONS
            }
        else:
            self._stations = {code.upper(): value for code, value in stations.items()}
        if edges is None:
            self._edges = frozenset((item.origin_code, item.destination_code) for item in SCHEDULES)
        else:
            self._edges = frozenset((left.upper(), right.upper()) for left, right in edges)

    def station_codes_for_city(self, city: str) -> set[str]:
        return {
            code for code, (_name, station_city) in self._stations.items() if station_city == city
        }

    def _codes_for_location(self, location: SegmentLocation) -> set[str]:
        if location.kind is LocationKind.CITY:
            return self.station_codes_for_city(location.city)
        if location.station_code is None:
            return set()
        return {location.station_code}

    def candidates(
        self,
        origin: SegmentLocation,
        destination: SegmentLocation,
    ) -> list[TransferHub]:
        origin_codes = self._codes_for_location(origin)
        destination_codes = self._codes_for_location(destination)
        if not origin_codes or not destination_codes:
            return []
        reachable_from_origin = {
            destination_code
            for start, destination_code in self._edges
            if start in origin_codes
        }
        reaching_destination = {
            start
            for start, destination_code in self._edges
            if destination_code in destination_codes
        }
        hub_codes = sorted(
            (reachable_from_origin & reaching_destination) - (origin_codes | destination_codes)
        )
        hubs: list[TransferHub] = []
        for station_code in hub_codes:
            station = self._stations.get(station_code)
            if station is None:
                continue
            station_name, city = station
            hubs.append(
                TransferHub(station_code=station_code, station_name=station_name, city=city)
            )
            if len(hubs) >= self._max_hubs:
                break
        return hubs
