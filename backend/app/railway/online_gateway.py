"""在线铁路查询网关：组合极速客户端、标准化映射与候选缓存。

工具与规划共用这一在线网关；只读查询，不写本地模拟库存，也不调用在线写接口。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date, datetime

from app.core.time import SHANGHAI_TZ, to_utc, utc_now
from app.railway.enums import (
    SEAT_TYPE_NAMES,
    SOURCE_ONLINE_JISU,
    AvailabilityStatus,
    SeatType,
)
from app.railway.online_cache import CachedCandidate, CandidateCache
from app.railway.online_client import JisuOnlineClient
from app.railway.online_errors import OnlineRailwayError, is_no_data
from app.railway.online_mapping import (
    StationDirectory,
    extract_ticket_records,
    map_line_stops,
    map_seats,
    map_ticket_record,
    raw_ticket_identity,
)
from app.railway.schemas import (
    AvailabilityData,
    SeatOffer,
    StationInfo,
    Train,
    TrainStop,
)

CancelCheck = Callable[[], bool]


def _baseline_seats(seats: list[SeatOffer]) -> list[SeatOffer]:
    """详情不带人数输入：按 required_passengers=1 重新给出基线可用性。"""

    result: list[SeatOffer] = []
    for seat in seats:
        if seat.remaining is None:
            availability = AvailabilityStatus.UNKNOWN
        elif seat.remaining >= 1:
            availability = AvailabilityStatus.AVAILABLE
        else:
            availability = AvailabilityStatus.INSUFFICIENT
        result.append(
            seat.model_copy(
                update={
                    "required_passengers": 1,
                    "availability": availability,
                }
            )
        )
    return result


def _identity_matches(
    cached: dict[str, str], current: dict[str, str]
) -> bool:
    if cached["trainno"] != current["trainno"]:
        return False
    for prefix in ("origin", "dest"):
        cached_code = cached[f"{prefix}_code"]
        current_code = current[f"{prefix}_code"]
        if cached_code and current_code:
            if cached_code != current_code:
                return False
        elif cached[f"{prefix}_name"] != current[f"{prefix}_name"]:
            return False
    return True


class OnlineRailwayGateway:
    def __init__(
        self,
        client: JisuOnlineClient,
        *,
        cache: CandidateCache[CachedCandidate] | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client = client
        self._clock = clock
        self._cache = cache or CandidateCache(clock=clock)

    def _now(self) -> datetime:
        return to_utc(self._clock())

    def is_cached(self, candidate_id: uuid.UUID) -> bool:
        return self._cache.get(str(candidate_id)) is not None

    def search(
        self,
        *,
        query_start: str,
        query_end: str,
        date_text: str,
        passenger_count: int,
        stations: list[StationInfo],
        cancel_check: CancelCheck | None = None,
    ) -> list[Train]:
        try:
            payload = self._client.fetch_ticket(
                query_start, query_end, date_text, cancel_check=cancel_check
            )
        except OnlineRailwayError as error:
            if is_no_data(error):
                return []
            raise
        departure_date = date.fromisoformat(date_text)
        directory = StationDirectory.from_stations(stations)
        records = extract_ticket_records(payload)
        queried_at = self._now()
        mapped: list[Train] = []
        seen: set[str] = set()
        for record in records:
            train = map_ticket_record(
                record,
                departure_date=departure_date,
                stations=directory,
                passenger_count=passenger_count,
                queried_at=queried_at,
            )
            if train is None:
                continue
            key = str(train.candidate_id)
            if key in seen:
                continue
            seen.add(key)
            self._cache.put(
                key,
                CachedCandidate(
                    candidate_id=key,
                    train=train,
                    query_start=query_start,
                    query_end=query_end,
                    query_date=date_text,
                    passenger_count=passenger_count,
                    identity=raw_ticket_identity(record),
                ),
            )
            mapped.append(train)
        return mapped

    def details(
        self,
        candidate_id: uuid.UUID,
        *,
        cancel_check: CancelCheck | None = None,
    ) -> tuple[Train, list[TrainStop] | None] | None:
        cached = self._cache.get(str(candidate_id))
        if cached is None:
            return None
        try:
            payload = self._client.fetch_line(
                cached.train.train_number,
                cached.query_date,
                cancel_check=cancel_check,
            )
        except OnlineRailwayError as error:
            if not is_no_data(error):
                raise
            payload = {"result": None}
        business_date = cached.train.departure_at.astimezone(SHANGHAI_TZ).date()
        stops = map_line_stops(payload, business_date=business_date)
        queried_at = self._now()
        train = cached.train.model_copy(
            update={
                "seats": _baseline_seats(cached.train.seats),
                "queried_at": queried_at,
                "source": SOURCE_ONLINE_JISU,
            }
        )
        return train, stops

    def stops(
        self,
        candidate_id: uuid.UUID,
        *,
        cancel_check: CancelCheck | None = None,
    ) -> list[TrainStop] | None:
        """在线候选经停：调用只读 /train/line；缓存未命中或无数据保持 None。"""

        cached = self._cache.get(str(candidate_id))
        if cached is None:
            return None
        try:
            payload = self._client.fetch_line(
                cached.train.train_number,
                cached.query_date,
                cancel_check=cancel_check,
            )
        except OnlineRailwayError as error:
            if not is_no_data(error):
                raise
            return None
        business_date = cached.train.departure_at.astimezone(SHANGHAI_TZ).date()
        return map_line_stops(payload, business_date=business_date)

    def check_availability(
        self,
        candidate_id: uuid.UUID,
        seat_type: SeatType,
        passenger_count: int,
        *,
        cancel_check: CancelCheck | None = None,
    ) -> AvailabilityData | None:
        cached = self._cache.get(str(candidate_id))
        if cached is None:
            return None
        try:
            payload = self._client.fetch_ticket(
                cached.query_start,
                cached.query_end,
                cached.query_date,
                cancel_check=cancel_check,
            )
        except OnlineRailwayError as error:
            if is_no_data(error):
                return None
            raise
        records = extract_ticket_records(payload)
        matched: dict[str, object] | None = None
        for record in records:
            if _identity_matches(cached.identity, raw_ticket_identity(record)):
                matched = record
                break
        if matched is None:
            return None
        offers = map_seats(matched, passenger_count)
        offer = next((item for item in offers if item.seat_type is seat_type), None)
        if offer is None:
            return None
        return AvailabilityData(
            candidate_id=cached.train.candidate_id,
            train_number=cached.train.train_number,
            seat_type=seat_type,
            seat_type_name=SEAT_TYPE_NAMES[seat_type],
            passenger_count=passenger_count,
            price_fen=offer.price_fen,
            remaining=offer.remaining,
            availability=offer.availability,
            source=SOURCE_ONLINE_JISU,
            queried_at=self._now(),
        )


__all__ = ["OnlineRailwayGateway"]
