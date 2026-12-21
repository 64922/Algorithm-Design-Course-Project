from __future__ import annotations

from datetime import date

import pytest
from planning_support import city_location, make_leg, make_passengers, make_plan, make_segment
from w08_plan_canvas_support import (
    DEFAULT_ROUTES,
    FIXED_NOW,
    CountingLookup,
    create_planned_trip,
    fake_plan,
    prepare_database,
    sh_dt,
)

from app.planning.canvas import build_canvas
from app.planning.modification import PlanConflictError, modify_trip
from app.planning.service import PlanningService
from app.railway.enums import AvailabilityStatus, SeatType
from app.railway.schemas import TrainStop
from app.trips import service as trips_service
from app.trips.enums import TripType
from app.trips.errors import TripRevisionConflict


def test_modify_trip_budget_only_keeps_legs_without_requery_and_reports_difference(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        lookup = CountingLookup(DEFAULT_ROUTES)
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
            )
            created = create_planned_trip(session, plan, lookup)
            lookup.calls.clear()
            result = modify_trip(
                session,
                trip_id=created.id,
                expected_revision=1,
                changes={
                    "budget": {"amount_fen": 30000, "scope": "TRIP_TOTAL"}
                },
                planning_service=PlanningService(
                    railway=lookup, clock=lambda: FIXED_NOW
                ),
                now=FIXED_NOW,
            )
        assert lookup.calls == []
        assert result.affected_segments == []
        assert result.plan.revision == 2
        assert result.plan.hard_budget is not None
        assert result.plan.hard_budget.amount_fen == 30000
        assert result.canvas.revision == 2
        assert result.canvas.total_price_fen == 40000
        assert result.canvas.per_passenger_fen == 20000
        assert result.canvas.budget_difference_fen == -10000
        assert any(c.code == "HARD_BUDGET_EXCEEDED" for c in result.canvas.conflicts)
        assert any("100.00" in c.message for c in result.canvas.conflicts)
        assert result.changes == {
            "budget": {"amount_fen": 30000, "scope": "TRIP_TOTAL"}
        }
        with database.session() as session:
            saved = trips_service.get_trip(session, created.id)
            assert saved.revision == 2
            assert [leg.service_snapshot.train_number for leg in saved.segments[0].legs] == [
                "G100"
            ]
    finally:
        database.dispose()


def test_stay_extension_nanjing_only_shifts_following_segments_and_queries_them(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        lookup = CountingLookup(DEFAULT_ROUTES)
        windows = {
            2: {
                "departure_after": sh_dt(26, 10),
                "arrival_before": sh_dt(26, 23),
            },
            3: {"departure_after": sh_dt(27, 7)},
        }
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.MULTI_CITY,
                segments=[
                    ("武汉", "南京", date(2026, 12, 25)),
                    ("南京", "上海", date(2026, 12, 26)),
                    ("上海", "杭州", date(2026, 12, 27)),
                ],
                windows=windows,
            )
            created = create_planned_trip(session, plan, lookup)
            first_legs = [
                leg.service_snapshot.candidate_id for leg in created.segments[0].legs
            ]
            lookup.calls.clear()
            result = modify_trip(
                session,
                trip_id=created.id,
                expected_revision=1,
                changes={"stay_extension": {"city": "南京", "extra_days": 1}},
                planning_service=PlanningService(
                    railway=lookup, clock=lambda: FIXED_NOW
                ),
                now=FIXED_NOW,
            )
        assert result.affected_segments == [2, 3]
        assert sorted({(call[0], call[1]) for call in lookup.calls}) == [
            ("上海", "杭州"),
            ("南京", "上海"),
        ]
        assert all(call[2] in {"2026-12-27", "2026-12-28"} for call in lookup.calls)
        segments = sorted(result.plan.segments, key=lambda item: item.position)
        assert [seg.constraints.departure_date for seg in segments] == [
            date(2026, 12, 25),
            date(2026, 12, 27),
            date(2026, 12, 28),
        ]
        assert segments[0].constraints.departure_after is None
        assert segments[1].constraints.departure_after == sh_dt(27, 10)
        assert segments[1].constraints.arrival_before == sh_dt(27, 23)
        assert segments[2].constraints.departure_after == sh_dt(28, 7)
        assert [
            leg.service_snapshot.candidate_id for leg in segments[0].legs
        ] == first_legs
        assert result.changes["stay_extension"] == {
            "city": "南京",
            "extra_days": 1,
        }
        assert result.canvas.segments[0].departure_date == "2026-12-25"
        assert result.canvas.segments[1].departure_date == "2026-12-27"
    finally:
        database.dispose()


def test_stay_extension_at_origin_shifts_all_segments(settings) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        lookup = CountingLookup(DEFAULT_ROUTES)
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
                windows={},
            )
            created = create_planned_trip(session, plan, lookup)
            lookup.calls.clear()
            result = modify_trip(
                session,
                trip_id=created.id,
                expected_revision=1,
                changes={"stay_extension": {"city": "武汉", "extra_days": 2}},
                planning_service=PlanningService(
                    railway=lookup, clock=lambda: FIXED_NOW
                ),
                now=FIXED_NOW,
            )
        assert result.affected_segments == [1, 2]
        assert [seg.constraints.departure_date for seg in result.plan.segments] == [
            date(2026, 12, 27),
            date(2026, 12, 28),
        ]
        assert sorted({(call[0], call[1]) for call in lookup.calls}) == [
            ("上海", "武汉"),
            ("武汉", "上海"),
        ]
    finally:
        database.dispose()


def test_modify_trip_infeasible_conflict_and_stale_revision_preserve_original(
    settings,
) -> None:
    prepare_database(settings)
    from app.database.session import Database

    database = Database(settings)
    try:
        lookup = CountingLookup(
            DEFAULT_ROUTES,
            allowed_dates={date(2026, 12, 25), date(2026, 12, 26)},
        )
        with database.session() as session:
            plan = fake_plan(
                session,
                trip_type=TripType.ROUND_TRIP,
                segments=[
                    ("武汉", "上海", date(2026, 12, 25)),
                    ("上海", "武汉", date(2026, 12, 26)),
                ],
            )
            created = create_planned_trip(session, plan, lookup)
            service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
            with pytest.raises(PlanConflictError) as conflict:
                modify_trip(
                    session,
                    trip_id=created.id,
                    expected_revision=1,
                    changes={"dates": ["2026-12-25", "2026-12-29"]},
                    planning_service=service,
                    now=FIXED_NOW,
                )
            assert conflict.value.code == "PLAN_CONFLICT"
            with pytest.raises(TripRevisionConflict) as stale:
                modify_trip(
                    session,
                    trip_id=created.id,
                    expected_revision=7,
                    changes={"title": "不应写入"},
                    planning_service=service,
                    now=FIXED_NOW,
                )
            assert stale.value.current_revision == 1
        with database.session() as session:
            saved = trips_service.get_trip(session, created.id)
            assert saved.revision == 1
            assert saved.title == "合成计划"
            assert [seg.constraints.departure_date for seg in saved.segments] == [
                date(2026, 12, 25),
                date(2026, 12, 26),
            ]
            assert all(seg.legs for seg in saved.segments)
    finally:
        database.dispose()


def test_canvas_covers_multicity_transfer_cross_night_and_missing_data() -> None:
    transfer_leg = make_leg(
        "WHN",
        "NKH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        position=1,
        train_number="G100",
        price_fen=10000,
        remaining=5,
    )
    outbound_leg = make_leg(
        "NKH",
        "SHH",
        sh_dt(25, 10, 45),
        sh_dt(25, 12, 15),
        position=2,
        train_number="G200",
        price_fen=12000,
        remaining=5,
    )
    night_leg = make_leg(
        "SHH",
        "HGH",
        sh_dt(26, 22, 30),
        sh_dt(27, 6, 30),
        position=1,
        train_number="D300",
        price_fen=15000,
        remaining=4,
    )
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                legs=[transfer_leg, outbound_leg],
                seat_types=[SeatType.SECOND_CLASS],
            ),
            make_segment(
                2,
                city_location("上海"),
                city_location("杭州"),
                date(2026, 12, 26),
                legs=[night_leg],
            ),
        ],
        passengers=make_passengers(2),
        trip_type=TripType.MULTI_CITY,
    )
    stops_map = {
        transfer_leg.service_snapshot.candidate_id: [
            TrainStop(sequence=1, station_name="武汉", station_code="WHN", day_offset=0),
            TrainStop(sequence=2, station_name="南京南", station_code="NKH", day_offset=0),
        ]
    }
    canvas = build_canvas(
        plan,
        stops_lookup=lambda candidate_id: stops_map.get(candidate_id),
    )
    assert canvas.trip_type is TripType.MULTI_CITY
    assert canvas.source.value == "LOCAL_SIMULATED"
    assert canvas.total_price_fen == (10000 + 12000 + 15000) * 2
    assert canvas.per_passenger_fen == 37000
    assert canvas.total_travel_minutes is not None
    first = canvas.segments[0]
    assert len(first.legs) == 2
    assert first.legs[0].stops and first.legs[0].stops[1].station_name == "南京南"
    assert first.legs[1].stops is None
    assert first.cost_fen == 44000
    assert first.legs[1].origin_station.station_code == "NKH"
    from app.core.time import SHANGHAI_TZ

    second = canvas.segments[1]
    assert (
        second.legs[0].departure_at.astimezone(SHANGHAI_TZ).date().isoformat()
        == "2026-12-26"
    )
    assert (
        second.legs[0].arrival_at.astimezone(SHANGHAI_TZ).date().isoformat()
        == "2026-12-27"
    )
    assert second.legs[0].duration_minutes == 480
    assert canvas.selected_option_id is not None
    assert second.options and second.options[0].transfer_count == 1


def test_canvas_marks_missing_price_remaining_stops_as_unknown_not_fabricated() -> None:
    missing_leg = make_leg(
        "WHN",
        "SHH",
        sh_dt(25, 9),
        sh_dt(25, 13),
        price_fen=None,
        remaining=None,
    )
    missing_leg = missing_leg.model_copy(
        update={
            "service_snapshot": missing_leg.service_snapshot.model_copy(
                update={"availability": AvailabilityStatus.UNKNOWN}
            )
        }
    )
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                legs=[missing_leg],
            )
        ],
        passengers=make_passengers(1),
    )
    canvas = build_canvas(plan)
    assert canvas.total_price_fen is None
    assert canvas.budget_difference_fen is None
    leg = canvas.segments[0].legs[0]
    assert leg.price_fen is None
    assert leg.remaining is None
    assert leg.availability == "UNKNOWN"
    assert leg.stops is None
    codes = {issue.code.value for issue in canvas.pending}
    assert {"PRICE_UNKNOWN", "AVAILABILITY_UNKNOWN"} <= codes
