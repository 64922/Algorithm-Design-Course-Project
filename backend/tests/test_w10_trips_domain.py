from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from trips_test_support import (
    NOW,
    _city_location,
    _draft,
    _leg,
    _local,
    _seed_passenger_ids,
    _segment,
    _station_location,
)

from app.core.config import Settings
from app.database.session import Database
from app.railway.enums import SeatType
from app.trips.enums import TripStatus, TripType
from app.trips.errors import TripNotFound, TripRevisionConflict, TripValidationError
from app.trips.models import Passenger, Trip, TripLeg, TripPassenger, TripSegment
from app.trips.service import (
    copy_trip,
    create_trip,
    delete_trip,
    get_trip,
    list_trip_summaries,
    mark_trip_saved,
    rename_trip,
)


def _trip_with_legs(
    passenger_ids: list[uuid.UUID],
    *,
    status: TripStatus = TripStatus.DRAFT,
    title: str = "武汉到上海",
    price_fen: int | None = 10000,
    round_trip: bool = False,
):
    outbound = _segment(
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
    segments = [outbound]
    if round_trip:
        segments.append(
            _segment(
                2,
                _station_location("AOH"),
                _station_location("HKN"),
                departure_date=date(2026, 12, 27),
                legs=[_leg("AOH", "HKN", _local(27, 14, 30), _local(27, 20),
                            price_fen=price_fen)],
            )
        )
    return _draft(
        *passenger_ids,
        segments=segments,
        trip_type=TripType.ROUND_TRIP if round_trip else TripType.ONE_WAY,
        status=status,
        title=title,
    )


def _counts(database: Database) -> dict[str, int]:
    with database.session() as session:
        return {
            model.__tablename__: int(
                session.scalar(select(func.count()).select_from(model)) or 0
            )
            for model in (Trip, TripSegment, TripLeg, TripPassenger, Passenger)
        }


def test_mark_saved_transitions_draft_with_clock_title_and_revision_conflict(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            created = create_trip(
                session,
                _trip_with_legs(passenger_ids[:2], title="原计划"),
                now=NOW,
            )
        assert created.status is TripStatus.DRAFT and created.revision == 1
        later = NOW + timedelta(minutes=10)
        with database.session() as session:
            saved = mark_trip_saved(
                session,
                created.id,
                expected_revision=1,
                title="  上海周末行  ",
                now=later,
            )
        assert saved.status is TripStatus.SAVED
        assert saved.revision == 2
        assert saved.title == "上海周末行"
        assert saved.created_at == NOW and saved.updated_at == later
        assert [seg.constraints.departure_date for seg in saved.segments] == [
            date(2026, 12, 25)
        ]
        assert saved.segments[0].legs[0].service_snapshot.train_number == "G1"

        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as stale:
                mark_trip_saved(session, created.id, expected_revision=1, now=later)
        assert stale.value.current_revision == 2

        even_later = later + timedelta(minutes=1)
        with database.session() as session:
            repeated = mark_trip_saved(
                session, created.id, expected_revision=2, now=even_later
            )
        assert repeated.revision == 3 and repeated.status is TripStatus.SAVED
        assert repeated.title == "上海周末行"

        for bad_title in ("", "   ", "长" * 201):
            with database.session() as session:
                with pytest.raises(TripValidationError):
                    mark_trip_saved(
                        session,
                        created.id,
                        expected_revision=3,
                        title=bad_title,
                        now=even_later,
                    )
        with database.session() as session:
            assert get_trip(session, created.id).revision == 3
            with pytest.raises(TripNotFound):
                mark_trip_saved(
                    session, uuid.uuid4(), expected_revision=1, now=even_later
                )
    finally:
        database.dispose()


def test_rename_preserves_status_content_and_rejects_invalid_titles(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            created = create_trip(
                session,
                _trip_with_legs(
                    passenger_ids[:2], status=TripStatus.SAVED, title="旧名称"
                ),
                now=NOW,
            )
        later = NOW + timedelta(minutes=3)
        with database.session() as session:
            renamed = rename_trip(
                session,
                created.id,
                expected_revision=1,
                title="  新名称  ",
                now=later,
            )
        assert renamed.title == "新名称"
        assert renamed.revision == 2
        assert renamed.status is TripStatus.SAVED
        assert renamed.updated_at == later
        assert renamed.segments[0].legs[0].price_fen == 10000

        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as stale:
                rename_trip(
                    session, created.id, expected_revision=1, title="过期", now=later
                )
        assert stale.value.current_revision == 2
        for bad_title in ("", "\t\n", "题" * 201):
            with database.session() as session:
                with pytest.raises(TripValidationError):
                    rename_trip(
                        session,
                        created.id,
                        expected_revision=2,
                        title=bad_title,
                        now=later,
                    )
        with database.session() as session:
            loaded = get_trip(session, created.id)
            assert loaded.title == "新名称" and loaded.revision == 2
            with pytest.raises(TripNotFound):
                rename_trip(
                    session, uuid.uuid4(), expected_revision=1, title="x", now=later
                )
    finally:
        database.dispose()


def test_copy_creates_independent_plan_rows_without_orders_or_shared_children(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            source = create_trip(
                session,
                _trip_with_legs(
                    passenger_ids[:2],
                    status=TripStatus.SAVED,
                    title="江南行",
                    round_trip=True,
                ),
                now=NOW,
            )
        before_source = get_trip_with_session(database, source.id)
        later = NOW + timedelta(hours=1)
        with database.session() as session:
            copied = copy_trip(
                session, source.id, expected_revision=1, now=later
            )
        assert copied.id != source.id
        assert copied.revision == 1
        assert copied.status is TripStatus.DRAFT
        assert copied.title == "江南行 · 副本"
        assert copied.created_at == later and copied.updated_at == later
        assert [p.id for p in copied.passengers] == [p.id for p in source.passengers]
        assert len(copied.segments) == len(source.segments) == 2
        source_segment_ids = {seg.id for seg in source.segments}
        source_leg_ids = {
            leg.id for seg in source.segments for leg in seg.legs
        }
        assert {seg.id for seg in copied.segments}.isdisjoint(source_segment_ids)
        assert {
            leg.id for seg in copied.segments for leg in seg.legs
        }.isdisjoint(source_leg_ids)
        assert [
            (seg.position, seg.origin.city, seg.destination.city)
            for seg in copied.segments
        ] == [
            (seg.position, seg.origin.city, seg.destination.city)
            for seg in source.segments
        ]
        assert copied.segments[0].legs[0].price_fen == 10000
        assert (
            copied.segments[0].legs[0].service_snapshot.candidate_id
            == source.segments[0].legs[0].service_snapshot.candidate_id
        )

        with database.session() as session:
            again = copy_trip(
                session,
                source.id,
                expected_revision=1,
                title="  自定义副本  ",
                now=later,
            )
        assert again.title == "自定义副本" and again.id not in {source.id, copied.id}
        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as stale:
                copy_trip(session, source.id, expected_revision=9, now=later)
        assert stale.value.current_revision == 1
        for bad_title in ("", "   ", "超" * 201):
            with database.session() as session:
                with pytest.raises(TripValidationError):
                    copy_trip(
                        session, source.id, expected_revision=1, title=bad_title
                    )
        with database.session() as session:
            with pytest.raises(TripNotFound):
                copy_trip(session, uuid.uuid4(), expected_revision=1, now=later)

        # 修改副本不影响原计划；删除副本不删除乘车人。
        with database.session() as session:
            saved_copy = mark_trip_saved(
                session, copied.id, expected_revision=1, title="已保存副本", now=later
            )
        assert saved_copy.status is TripStatus.SAVED
        counts_before_delete = _counts(database)
        with database.session() as session:
            deleted_id = delete_trip(session, copied.id, expected_revision=2)
        assert deleted_id == copied.id
        after = get_trip_with_session(database, source.id)
        assert after == before_source
        counts_after = _counts(database)
        assert counts_after["trips"] == counts_before_delete["trips"] - 1
        assert counts_after["trip_segments"] == counts_before_delete["trip_segments"] - 2
        assert counts_after["trip_legs"] == counts_before_delete["trip_legs"] - 2
        assert counts_after["trip_passengers"] == counts_before_delete["trip_passengers"] - 2
        assert counts_after["passengers"] == counts_before_delete["passengers"] == 5
    finally:
        database.dispose()


def test_delete_cascades_only_trip_children_and_keeps_passengers_and_other_trips(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            first = create_trip(
                session,
                _trip_with_legs(passenger_ids[:2], title="将删除", round_trip=True),
                now=NOW,
            )
            second = create_trip(
                session,
                _trip_with_legs(passenger_ids[2:3], title="保留计划"),
                now=NOW + timedelta(seconds=1),
            )
        before = _counts(database)
        assert before["passengers"] == 5
        with database.session() as session:
            with pytest.raises(TripRevisionConflict) as stale:
                delete_trip(session, first.id, expected_revision=8)
        assert stale.value.current_revision == 1
        with database.session() as session:
            assert get_trip(session, first.id).revision == 1
        with database.session() as session:
            assert delete_trip(session, first.id, expected_revision=1) == first.id
        with database.session() as session:
            with pytest.raises(TripNotFound):
                get_trip(session, first.id)
            with pytest.raises(TripNotFound):
                delete_trip(session, first.id, expected_revision=1)
            kept = get_trip(session, second.id)
            assert kept.title == "保留计划"
            assert [p.id for p in kept.passengers] == [passenger_ids[2]]
            names = list(
                session.scalars(select(Passenger.display_name).order_by(Passenger.position))
            )
        assert names == ["本人", "小王", "小李", "小张", "小陈"]
        after = _counts(database)
        assert after["trips"] == before["trips"] - 1
        assert after["trip_segments"] == before["trip_segments"] - 2
        assert after["trip_legs"] == before["trip_legs"] - 2
        assert after["trip_passengers"] == before["trip_passengers"] - 2
        assert after["passengers"] == before["passengers"] == 5
    finally:
        database.dispose()


def test_list_summaries_filters_title_and_city_and_reports_unknown_total(
    settings: Settings,
) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            shanghai = create_trip(
                session,
                _trip_with_legs(
                    passenger_ids[:2],
                    status=TripStatus.SAVED,
                    title="上海周末行",
                    price_fen=10000,
                    round_trip=True,
                ),
                now=NOW,
            )
        later = NOW + timedelta(minutes=5)
        with database.session() as session:
            chongqing = create_trip(
                session,
                _draft(
                    passenger_ids[0],
                    title="成渝单线",
                    segments=[
                        _segment(
                            1,
                            _city_location("成都"),
                            _city_location("重庆"),
                            departure_date=date(2026, 12, 28),
                        )
                    ],
                ),
                now=later,
            )
        latest = NOW + timedelta(minutes=10)
        with database.session() as session:
            unknown = create_trip(
                session,
                _trip_with_legs(
                    passenger_ids[:1],
                    title="未知票价",
                    price_fen=None,
                ),
                now=latest,
            )
        with database.session() as session:
            items = list_trip_summaries(session)
        assert [item.id for item in items] == [unknown.id, chongqing.id, shanghai.id]
        first = items[2]
        assert first.title == "上海周末行"
        assert first.status is TripStatus.SAVED
        assert first.trip_type is TripType.ROUND_TRIP
        assert first.revision == 1
        assert first.created_at == NOW and first.updated_at == NOW
        assert first.origin_city == "武汉" and first.destination_city == "武汉"
        assert first.cities == ["武汉", "上海", "武汉"]
        assert first.departure_date == date(2026, 12, 25)
        assert first.end_date == date(2026, 12, 27)
        assert first.passenger_count == 2
        assert first.passenger_names == ["本人", "小王"]
        assert first.segment_count == 2
        assert first.total_price_fen == (10000 + 10000) * 2
        missing_price = items[0]
        assert missing_price.status is TripStatus.DRAFT
        assert missing_price.total_price_fen is None
        assert missing_price.cities == ["武汉", "上海"]
        draft_only = items[1]
        assert draft_only.status is TripStatus.DRAFT
        assert draft_only.cities == ["成都", "重庆"]
        assert draft_only.total_price_fen is None
        assert draft_only.passenger_count == 1
        assert draft_only.departure_date == date(2026, 12, 28)

        with database.session() as session:
            assert [i.id for i in list_trip_summaries(session, query="上海")] == [
                unknown.id,
                shanghai.id,
            ]
            assert [i.id for i in list_trip_summaries(session, query=" 成都 ")] == [
                chongqing.id
            ]
            assert [i.id for i in list_trip_summaries(session, query="周末")] == [
                shanghai.id
            ]
            assert list_trip_summaries(session, query="哈尔滨") == []
            assert len(list_trip_summaries(session, query="  ")) == 3
    finally:
        database.dispose()


def test_trips_persist_across_database_restart(settings: Settings) -> None:
    database, passenger_ids = _seed_passenger_ids(settings)
    try:
        with database.session() as session:
            created = create_trip(
                session,
                _trip_with_legs(passenger_ids[:2], title="重启计划", round_trip=True),
                now=NOW,
            )
            mark_trip_saved(
                session,
                created.id,
                expected_revision=1,
                title="重启后保留",
                now=NOW + timedelta(minutes=1),
            )
    finally:
        database.dispose()

    reopened = Database(settings)
    try:
        with reopened.session() as session:
            loaded = get_trip(session, created.id)
            summaries = list_trip_summaries(session, query="重启")
        assert loaded.title == "重启后保留"
        assert loaded.status is TripStatus.SAVED
        assert loaded.revision == 2
        assert len(loaded.segments) == 2
        assert loaded.segments[0].legs[0].service_snapshot.train_number == "G1"
        assert [item.id for item in summaries] == [created.id]
        assert summaries[0].status is TripStatus.SAVED
    finally:
        reopened.dispose()


def get_trip_with_session(database: Database, trip_id: uuid.UUID):
    with database.session() as session:
        return get_trip(session, trip_id)
