from __future__ import annotations

import threading
import uuid
from datetime import date

import pytest
from sqlalchemy import select
from trips_test_support import (
    NOW,
    _draft,
    _leg,
    _local,
    _seed_passenger_ids,
    _segment,
    _station_location,
)

from app.core.config import Settings
from app.railway.enums import SeatType
from app.trips.errors import TripNotFound, TripRevisionConflict
from app.trips.models import TripLeg, TripPassenger, TripSegment
from app.trips.service import create_trip, get_trip, save_trip


def _draft_with_title(passenger_id: uuid.UUID, title: str, price_fen: int):
    segment = _segment(
        1,
        _station_location("HKN"),
        _station_location("AOH"),
        departure_date=date(2026, 12, 25),
        legs=[
            _leg(
                "HKN",
                "AOH",
                _local(25, 7, 38),
                _local(25, 13, 2),
                seat_type=SeatType.SECOND_CLASS,
                price_fen=price_fen,
            )
        ],
    )
    return _draft(passenger_id, segments=[segment], title=title)


def test_stale_save_is_atomic_and_does_not_partially_replace_children(settings: Settings) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        first, second = passenger_ids[0], passenger_ids[1]
        original = _draft_with_title(first, "原计划", 10000)
        with database.session() as session:
            created = create_trip(session, original, now=NOW)
            trip_id = created.id
        newer = _draft_with_title(first, "新版本", 20000)
        with database.session() as session:
            saved = save_trip(session, trip_id, newer, expected_revision=1, now=NOW)
        assert saved.revision == 2

        stale = _draft_with_title(second, "过期写入", 99000)
        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as conflict:
                save_trip(session, trip_id, stale, expected_revision=1, now=NOW)
            assert conflict.value.expected_revision == 1
            assert conflict.value.current_revision == 2
        with database.session() as session:
            with pytest.raises(TripNotFound):
                save_trip(session, uuid.uuid4(), stale, expected_revision=1, now=NOW)

        with database.session() as session:
            loaded = get_trip(session, trip_id)
            segment_count = len(list(session.scalars(select(TripSegment))))
            leg_count = len(list(session.scalars(select(TripLeg))))
            link_count = len(list(session.scalars(select(TripPassenger))))
        assert loaded.title == "新版本"
        assert loaded.revision == 2
        assert loaded.segments[0].legs[0].price_fen == 20000
        assert [item.id for item in loaded.passengers] == [first]
        assert (segment_count, leg_count, link_count) == (1, 1, 1)
    finally:
        database.dispose()


def test_concurrent_saves_with_same_expected_revision_lose_no_updates(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        first, second = passenger_ids[0], passenger_ids[1]
        with database.session() as session:
            created = create_trip(
                session,
                _draft_with_title(first, "初始", 10000),
                now=NOW,
            )
            trip_id = created.id
        drafts = [
            _draft_with_title(first, "并发一", 11000),
            _draft_with_title(second, "并发二", 22000),
        ]
        barrier = threading.Barrier(2)
        outcomes: list[tuple[str, int | str]] = []
        lock = threading.Lock()

        def worker(draft) -> None:  # type: ignore[no-untyped-def]
            barrier.wait(timeout=5)
            try:
                with database.session() as session:
                    saved = save_trip(
                        session,
                        trip_id,
                        draft,
                        expected_revision=1,
                        now=NOW,
                    )
                    result: tuple[str, int | str] = ("ok", saved.title)
            except TripRevisionConflict as error:
                result = ("conflict", error.current_revision)
            with lock:
                outcomes.append(result)

        threads = [threading.Thread(target=worker, args=(draft,)) for draft in drafts]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()

        assert len(outcomes) == 2
        ok = [item for item in outcomes if item[0] == "ok"]
        conflict = [item for item in outcomes if item[0] == "conflict"]
        assert len(ok) == 1 and len(conflict) == 1
        assert conflict[0][1] == 2
        winner_title = str(ok[0][1])
        winner = next(draft for draft in drafts if draft.title == winner_title)
        winner_price = winner.segments[0].legs[0].price_fen
        winner_passenger = winner.passenger_ids[0]

        with database.session() as session:
            loaded = get_trip(session, trip_id)
        assert loaded.revision == 2
        assert loaded.title == winner_title
        assert loaded.segments[0].legs[0].price_fen == winner_price
        assert [item.id for item in loaded.passengers] == [winner_passenger]
    finally:
        database.dispose()
