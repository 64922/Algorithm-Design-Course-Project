from __future__ import annotations

import logging
from datetime import UTC, date, datetime

import pytest
from planning_support import (
    NOW,
    budget,
    city_location,
    make_passengers,
    make_plan,
    make_segment,
    make_train,
    offer,
    sh_dt,
)

from app.core.config import Settings
from app.core.time import to_utc
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.planning.enums import (
    CoverageMode,
    ExpansionReason,
    GapSeverity,
    IssueCode,
    OptionVerdict,
)
from app.planning.service import PlanningService
from app.planning.transfer import LocalTransferRelation, StationTransferPolicy, StationTransferRule
from app.railway.enums import SeatType, TrainType
from app.railway.schemas import Train
from app.railway.seed import seed_simulated_railway
from app.trips.enums import BudgetMode, BudgetScope

FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)


class FakeLookup:
    def __init__(
        self,
        routes: dict[tuple[str, str], list[Train]],
        failures: set[tuple[str, str]] | None = None,
    ) -> None:
        self.routes = routes
        self.failures = failures or set()
        self.calls: list[tuple[str, str, datetime, datetime]] = []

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
        self.calls.append((origin, destination, departure_from, departure_to))
        if (origin, destination) in self.failures:
            raise RuntimeError("secret failure C:\\Users\\private\\railmind.db API_KEY=sk-secret")
        trains = self.routes.get((origin, destination), [])
        filtered = [
            train
            for train in trains
            if to_utc(departure_from)
            <= to_utc(train.departure_at)
            < to_utc(departure_to)
        ]
        if train_types:
            filtered = [train for train in filtered if train.train_type in set(train_types)]
        if seat_types:
            filtered = [
                train
                for train in filtered
                if any(seat.seat_type in set(seat_types) for seat in train.seats)
            ]
        return sorted(
            filtered,
            key=lambda train: (train.departure_at, train.train_number, str(train.candidate_id)),
        )


def _second_class_train(
    train_number: str,
    origin: str,
    destination: str,
    departure: datetime,
    arrival: datetime,
    *,
    price_fen: int | None = 30000,
    remaining: int | None = 10,
    extra_seats: list[object] | None = None,
) -> Train:
    seats = [offer(SeatType.SECOND_CLASS, price_fen, remaining)]
    if extra_seats:
        seats.extend(extra_seats)  # type: ignore[arg-type]
    return make_train(train_number, origin, destination, departure, arrival, seats=seats)


def _beijing_shanghai_routes() -> dict[tuple[str, str], list[Train]]:
    return {
        ("北京", "上海"): [
            _second_class_train(
                "G531",
                "VNP",
                "AOH",
                sh_dt(25, 6, 8),
                sh_dt(25, 12, 4),
                price_fen=39000,
                remaining=2,
            )
        ],
        ("北京", "HKN"): [
            _second_class_train(
                "D901",
                "BXP",
                "HKN",
                sh_dt(25, 21, 0),
                sh_dt(26, 6, 0),
                price_fen=26000,
                remaining=5,
            )
        ],
        ("HKN", "上海"): [
            _second_class_train(
                "G2368",
                "HKN",
                "AOH",
                sh_dt(26, 7, 38),
                sh_dt(26, 13, 2),
                price_fen=37100,
                remaining=5,
            )
        ],
        ("北京", "WHN"): [
            _second_class_train(
                "G501",
                "BXP",
                "WHN",
                sh_dt(25, 8, 0),
                sh_dt(25, 12, 0),
                price_fen=33000,
                remaining=10,
            )
        ],
        ("WHN", "上海"): [
            _second_class_train(
                "G1022",
                "WHN",
                "AOH",
                sh_dt(26, 9, 0),
                sh_dt(26, 13, 45),
                price_fen=37100,
                remaining=10,
            )
        ],
    }


def _segment_plan(
    *,
    passengers: int = 1,
    origin: str = "北京",
    destination: str = "上海",
    seat_types: list[SeatType] | None = None,
    direct_only: bool = False,
    hard_budget: object | None = None,
    preferred_budget: object | None = None,
    plan_direct_only: bool = False,
    departure_after: datetime | None = None,
    arrival_before: datetime | None = None,
):
    segment = make_segment(
        1,
        city_location(origin),
        city_location(destination),
        date(2026, 12, 25),
        seat_types=seat_types,
        direct_only=direct_only,
        departure_after=departure_after,
        arrival_before=arrival_before,
    )
    return make_plan(
        [segment],
        passengers=make_passengers(passengers),
        hard_budget=hard_budget,  # type: ignore[arg-type]
        preferred_budget=preferred_budget,  # type: ignore[arg-type]
        direct_only=plan_direct_only,
    )


def test_direct_satisfies_hard_conditions_skips_transfer_expansion() -> None:
    lookup = FakeLookup(_beijing_shanghai_routes())
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(passengers=1, seat_types=[SeatType.SECOND_CLASS])
    result = service.plan_trip(plan)
    assert len(result.feasible) == 1
    assert result.feasible[0].verdict is OptionVerdict.FEASIBLE
    assert result.feasible[0].option.segments[0].legs[0].service_snapshot.train_number == "G531"
    assert result.conflicts == []
    scope = result.search_scope
    assert scope.coverage_mode is CoverageMode.DIRECT_ONLY
    assert scope.direct_only is False
    assert scope.expanded_segment_positions == []
    segment_scope = scope.segments[0]
    assert segment_scope.transfer_expanded is False
    assert segment_scope.expansion_reason is ExpansionReason.DIRECT_SATISFIES_HARD_CONSTRAINTS
    assert segment_scope.transfer_hubs_checked == []
    assert segment_scope.direct_train_count == 1
    assert segment_scope.direct_option_count == 1
    assert "仅查直达" in scope.coverage_note or "未扩展" in " ".join(segment_scope.missing_coverage)
    assert [call[:2] for call in lookup.calls] == [("北京", "上海")]
    assert result.source.value == "LOCAL_SIMULATED"
    assert result.queried_at == FIXED_NOW
    assert scope.queried_at == FIXED_NOW
    assert scope.optimality_claim == "NOT_GLOBAL_OPTIMUM"
    assert "不宣称全网最优" in result.disclaimer or "不宣称全网最优" in scope.coverage_note


def test_compare_transfers_expands_each_segment_to_at_most_three_hubs() -> None:
    lookup = FakeLookup(_beijing_shanghai_routes())
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(passengers=1, seat_types=[SeatType.SECOND_CLASS])
    result = service.plan_trip(plan, compare_transfers=True)
    scope = result.search_scope
    assert scope.coverage_mode is CoverageMode.DIRECT_PLUS_TRANSFER
    assert scope.expanded_segment_positions == [1]
    segment_scope = scope.segments[0]
    assert segment_scope.transfer_expanded is True
    assert segment_scope.expansion_reason is ExpansionReason.COMPARE_TRANSFERS_REQUESTED
    assert [hub.station_code for hub in segment_scope.transfer_hubs_checked] == ["HKN", "WHN"]
    assert len(segment_scope.transfer_hubs_checked) <= 3
    assert segment_scope.transfer_hubs_checked[0].inbound_train_count == 1
    assert segment_scope.transfer_hubs_checked[0].outbound_train_count == 1
    assert segment_scope.transfer_hubs_checked[0].transfer_option_count == 1
    assert len(lookup.calls) <= 1 + 3 * 2

    feasible_trains = {
        tuple(leg.service_snapshot.train_number for leg in evaluation.option.segments[0].legs)
        for evaluation in result.feasible
    }
    assert ("G531",) in feasible_trains
    assert ("D901", "G2368") in feasible_trains
    transfer_eval = next(
        evaluation
        for evaluation in result.feasible
        if len(evaluation.option.segments[0].legs) == 2
    )
    assert transfer_eval.transfer_wait_minutes == 98
    assert transfer_eval.total_travel_minutes == 540 + 324 + 98
    assert transfer_eval.total_price_fen == 63100
    assert transfer_eval.option.segments[0].legs[0].source.value == "LOCAL_SIMULATED"
    assert transfer_eval.option.segments[0].legs[0].service_snapshot.queried_at == NOW
    assert any(
        issue.code is IssueCode.TRANSFER_WAIT_TOO_LONG
        for conflict in result.conflicts
        for issue in conflict.conflicts
    )


def test_direct_failure_expands_transfers_and_direct_only_never_expands() -> None:
    lookup = FakeLookup(_beijing_shanghai_routes())
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(passengers=3, seat_types=[SeatType.SECOND_CLASS])
    result = service.plan_trip(plan)
    assert result.search_scope.expanded_segment_positions == [1]
    assert (
        result.search_scope.segments[0].expansion_reason
        is ExpansionReason.DIRECT_CANNOT_SATISFY_HARD_CONSTRAINTS
    )
    assert any(evaluation.verdict is OptionVerdict.FEASIBLE for evaluation in result.feasible)
    assert any(
        issue.code is IssueCode.INSUFFICIENT_AVAILABILITY
        for conflict in result.conflicts
        for issue in conflict.conflicts
    )

    direct_lookup = FakeLookup(_beijing_shanghai_routes())
    direct_service = PlanningService(railway=direct_lookup, clock=lambda: FIXED_NOW)
    direct_plan = _segment_plan(
        passengers=3,
        seat_types=[SeatType.SECOND_CLASS],
        plan_direct_only=True,
    )
    direct_result = direct_service.plan_trip(direct_plan, compare_transfers=True)
    assert direct_result.feasible == []
    assert direct_result.search_scope.expanded_segment_positions == []
    assert direct_result.search_scope.coverage_mode is CoverageMode.DIRECT_ONLY
    assert direct_result.search_scope.direct_only is True
    segment_scope = direct_result.search_scope.segments[0]
    assert segment_scope.transfer_expanded is False
    assert segment_scope.expansion_reason is ExpansionReason.DIRECT_ONLY_REQUESTED
    assert segment_scope.transfer_hubs_checked == []
    assert [call[:2] for call in direct_lookup.calls] == [("北京", "上海")]
    assert any(
        gap.code is IssueCode.DIRECT_ONLY_UNAVAILABLE
        and gap.severity is GapSeverity.CONFLICT
        and "仅查直达" in gap.message
        for gap in direct_result.coverage_gaps
    )

    segment_direct_lookup = FakeLookup(_beijing_shanghai_routes())
    segment_direct_service = PlanningService(
        railway=segment_direct_lookup,
        clock=lambda: FIXED_NOW,
    )
    segment_direct_plan = _segment_plan(
        passengers=3,
        seat_types=[SeatType.SECOND_CLASS],
        direct_only=True,
    )
    segment_direct_result = segment_direct_service.plan_trip(
        segment_direct_plan, compare_transfers=True
    )
    assert segment_direct_result.search_scope.expanded_segment_positions == []
    assert segment_direct_result.search_scope.coverage_mode is CoverageMode.DIRECT_ONLY
    assert (
        segment_direct_result.search_scope.segments[0].expansion_reason
        is ExpansionReason.SEGMENT_DIRECT_ONLY
    )
    assert [call[:2] for call in segment_direct_lookup.calls] == [("北京", "上海")]


def test_direct_only_uncovered_route_reports_explicit_gap_not_transfer() -> None:
    routes = {
        ("北京", "HKN"): [
            _second_class_train(
                "D901", "BXP", "HKN", sh_dt(25, 21, 0), sh_dt(26, 6, 0)
            )
        ],
        ("HKN", "上海"): [
            _second_class_train(
                "G2368", "HKN", "AOH", sh_dt(26, 7, 38), sh_dt(26, 13, 2)
            )
        ],
    }
    lookup = FakeLookup(routes)
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(
        passengers=1,
        seat_types=[SeatType.SECOND_CLASS],
        plan_direct_only=True,
    )
    result = service.plan_trip(plan)
    assert result.feasible == []
    assert result.conflicts == []
    gap = result.coverage_gaps[0]
    assert gap.code is IssueCode.DIRECT_ONLY_UNAVAILABLE
    assert gap.severity is GapSeverity.CONFLICT
    assert "仅查直达" in gap.message
    assert result.search_scope.segments[0].direct_train_count == 0
    assert result.search_scope.segments[0].transfer_expanded is False


def test_budget_availability_preferred_and_unknown_results_in_service() -> None:
    routes = {
        ("武汉", "上海"): [
            _second_class_train(
                "G2368", "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2),
                price_fen=37100, remaining=2,
            ),
            _second_class_train(
                "D3012", "WDN", "SNH", sh_dt(25, 8, 15), sh_dt(25, 14, 20),
                price_fen=26000, remaining=30,
            ),
            _second_class_train(
                "D3096", "WDN", "SNH", sh_dt(25, 22, 30), sh_dt(26, 6, 30),
                price_fen=24000, remaining=12,
            ),
        ]
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = _segment_plan(
        passengers=2,
        origin="武汉",
        destination="上海",
        seat_types=[SeatType.SECOND_CLASS],
        hard_budget=budget(50000, BudgetScope.TRIP_TOTAL),
    )
    result = service.plan_trip(plan)
    assert [item.total_price_fen for item in result.feasible] == [48000]
    assert result.feasible[0].option.segments[0].legs[0].service_snapshot.train_number == "D3096"
    conflict_codes = {
        (evaluation.option.segments[0].legs[0].service_snapshot.train_number, issue.code)
        for evaluation in result.conflicts
        for issue in evaluation.conflicts
    }
    assert ("G2368", IssueCode.HARD_BUDGET_EXCEEDED) in conflict_codes
    assert ("D3012", IssueCode.HARD_BUDGET_EXCEEDED) in conflict_codes
    assert result.search_scope.segments[0].transfer_expanded is False

    exact_plan = _segment_plan(
        passengers=2,
        origin="武汉",
        destination="上海",
        seat_types=[SeatType.SECOND_CLASS],
        hard_budget=budget(48000, BudgetScope.TRIP_TOTAL),
    )
    exact = service.plan_trip(exact_plan)
    assert any(
        item.total_price_fen == 48000 for item in exact.feasible
    )

    preferred_plan = _segment_plan(
        passengers=2,
        origin="武汉",
        destination="上海",
        seat_types=[SeatType.SECOND_CLASS],
        preferred_budget=budget(1000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    preferred = service.plan_trip(preferred_plan)
    assert len(preferred.feasible) == 3
    assessment = preferred.feasible[0].budget_assessments[0]
    assert assessment.budget.mode is BudgetMode.PREFERRED
    assert assessment.excluded is False
    assert assessment.within is False
    assert "不排除" in assessment.message

    three_plan = _segment_plan(
        passengers=3,
        origin="武汉",
        destination="上海",
        seat_types=[SeatType.SECOND_CLASS],
    )
    three = service.plan_trip(three_plan)
    g2368 = [
        evaluation
        for evaluation in three.conflicts
        if evaluation.option.segments[0].legs[0].service_snapshot.train_number == "G2368"
    ]
    assert g2368
    assert any(
        issue.code is IssueCode.INSUFFICIENT_AVAILABILITY for issue in g2368[0].conflicts
    )
    assert len(three.feasible) == 2

    unknown_routes = {
        ("武汉", "上海"): [
            make_train(
                "G1022",
                "WHN",
                "AOH",
                sh_dt(25, 9, 0),
                sh_dt(25, 13, 45),
                seats=[
                    offer(SeatType.BUSINESS_CLASS, None, None),
                ],
            )
        ]
    }
    unknown_service = PlanningService(
        railway=FakeLookup(unknown_routes),
        clock=lambda: FIXED_NOW,
    )
    unknown_plan = _segment_plan(
        passengers=1,
        origin="武汉",
        destination="上海",
        seat_types=[SeatType.BUSINESS_CLASS],
    )
    unknown = unknown_service.plan_trip(unknown_plan)
    assert unknown.feasible == []
    assert unknown.conflicts == []
    assert len(unknown.unverified) == 1
    assert unknown.unverified[0].verdict is OptionVerdict.UNVERIFIED
    assert {issue.code for issue in unknown.unverified[0].pending} == {
        IssueCode.PRICE_UNKNOWN,
        IssueCode.AVAILABILITY_UNKNOWN,
    }
    assert unknown.unverified[0].total_price_fen is None


def test_query_failure_is_unverified_gap_not_no_ticket_and_logs_redacted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    lookup = FakeLookup({}, failures={("北京", "上海")})
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(
        passengers=1,
        seat_types=[SeatType.SECOND_CLASS],
        plan_direct_only=True,
    )
    with caplog.at_level(logging.INFO, logger="railmind.planning"):
        result = service.plan_trip(plan)
    assert result.feasible == []
    assert result.conflicts == []
    assert result.coverage_gaps
    gap = result.coverage_gaps[0]
    assert gap.code is IssueCode.DATA_UNAVAILABLE
    assert gap.severity is GapSeverity.UNVERIFIED
    assert "不判为无票" in gap.message or "不视为无票" in gap.message
    assert "secret" not in result.model_dump_json().lower()
    assert "railmind.db" not in result.model_dump_json().lower()
    records = [record for record in caplog.records if record.name == "railmind.planning"]
    assert records
    message = records[0].getMessage()
    assert "direct" in message
    assert "RuntimeError" in message
    for forbidden in ("secret", "private", "railmind.db", "c:\\", "traceback"):
        assert forbidden not in message.lower()
    assert records[0].exc_info is None


def test_transfer_hub_query_failure_is_pending_gap_and_marked_in_scope(
    caplog: pytest.LogCaptureFixture,
) -> None:
    routes = _beijing_shanghai_routes()
    lookup = FakeLookup(routes, failures={("北京", "HKN")})
    service = PlanningService(railway=lookup, clock=lambda: FIXED_NOW)
    plan = _segment_plan(passengers=1, seat_types=[SeatType.SECOND_CLASS])
    with caplog.at_level(logging.INFO, logger="railmind.planning"):
        result = service.plan_trip(plan, compare_transfers=True)
    hub = result.search_scope.segments[0].transfer_hubs_checked[0]
    assert hub.station_code == "HKN"
    assert hub.lookup_failed is True
    assert any(
        gap.code is IssueCode.DATA_UNAVAILABLE
        and gap.severity is GapSeverity.UNVERIFIED
        and gap.station_code == "HKN"
        for gap in result.coverage_gaps
    )
    assert any(evaluation.verdict is OptionVerdict.FEASIBLE for evaluation in result.feasible)


def test_transfer_relation_override_and_stricter_policy_in_service() -> None:
    class FixedRelation(LocalTransferRelation):
        def candidates(self, origin, destination):  # type: ignore[no-untyped-def]
            from app.planning.transfer import TransferHub

            return [TransferHub(station_code="HKN", station_name="汉口", city="武汉")]

    lookup = FakeLookup(_beijing_shanghai_routes())
    strict = StationTransferPolicy(
        station_rules=[StationTransferRule(station_code="HKN", min_minutes=120, max_minutes=180)]
    )
    service = PlanningService(
        railway=lookup,
        clock=lambda: FIXED_NOW,
        transfer_policy=strict,
        transfer_relation=FixedRelation(),
    )
    plan = _segment_plan(passengers=1, seat_types=[SeatType.SECOND_CLASS])
    result = service.plan_trip(plan, compare_transfers=True)
    assert [hub.station_code for hub in result.search_scope.segments[0].transfer_hubs_checked] == [
        "HKN"
    ]
    assert any(
        issue.code is IssueCode.TRANSFER_WAIT_TOO_SHORT
        for conflict in result.conflicts
        for issue in conflict.conflicts
    )


@pytest.fixture
def seeded_railway(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    return database


def test_integration_with_local_simulated_railway_budget_availability_and_unknown(
    seeded_railway: Database,
) -> None:
    database = seeded_railway
    try:
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        plan = _segment_plan(
            passengers=2,
            origin="武汉",
            destination="上海",
            seat_types=[SeatType.SECOND_CLASS],
            hard_budget=budget(50000, BudgetScope.TRIP_TOTAL),
        )
        result = service.plan_trip(plan)
        assert result.source.value == "LOCAL_SIMULATED"
        assert result.queried_at == FIXED_NOW
        assert result.search_scope.coverage_mode is CoverageMode.DIRECT_ONLY
        assert result.search_scope.segments[0].direct_train_count == 4
        feasible_trains = [
            evaluation.option.segments[0].legs[0].service_snapshot.train_number
            for evaluation in result.feasible
        ]
        assert feasible_trains == ["D3096"]
        conflict_trains = {
            evaluation.option.segments[0].legs[0].service_snapshot.train_number
            for evaluation in result.conflicts
        }
        assert {"G2368", "G1022", "D3012"} <= conflict_trains
        assert all(
            IssueCode.HARD_BUDGET_EXCEEDED in {issue.code for issue in evaluation.conflicts}
            for evaluation in result.conflicts
        )
        assert result.feasible[0].total_price_fen == 48000
        assert result.feasible[0].option.segments[0].legs[0].source.value == "LOCAL_SIMULATED"
        assert (
            result.feasible[0].option.segments[0].legs[0].service_snapshot.queried_at
            == FIXED_NOW
        )

        three_plan = _segment_plan(
            passengers=3,
            origin="武汉",
            destination="上海",
            seat_types=[SeatType.SECOND_CLASS],
        )
        three = service.plan_trip(three_plan)
        g2368 = [
            evaluation
            for evaluation in three.conflicts
            if evaluation.option.segments[0].legs[0].service_snapshot.train_number == "G2368"
        ]
        assert g2368
        assert any(
            issue.code is IssueCode.INSUFFICIENT_AVAILABILITY for issue in g2368[0].conflicts
        )

        business_plan = _segment_plan(
            passengers=1,
            origin="武汉",
            destination="上海",
            seat_types=[SeatType.BUSINESS_CLASS],
        )
        business = service.plan_trip(business_plan)
        assert business.feasible
        assert len(business.unverified) == 1
        pending_codes = {issue.code for issue in business.unverified[0].pending}
        assert IssueCode.PRICE_UNKNOWN in pending_codes
        assert IssueCode.AVAILABILITY_UNKNOWN in pending_codes
        assert (
            business.unverified[0].option.segments[0].legs[0].service_snapshot.train_number
            == "G1022"
        )
    finally:
        database.dispose()


def test_integration_transfer_expansion_same_station_and_direct_only(
    seeded_railway: Database,
) -> None:
    database = seeded_railway
    try:
        service = PlanningService(database, clock=lambda: FIXED_NOW)
        compare_plan = _segment_plan(
            passengers=1,
            seat_types=[SeatType.SECOND_CLASS],
        )
        compared = service.plan_trip(compare_plan, compare_transfers=True)
        scope = compared.search_scope
        assert scope.coverage_mode is CoverageMode.DIRECT_PLUS_TRANSFER
        assert [hub.station_code for hub in scope.segments[0].transfer_hubs_checked] == [
            "HKN",
            "WHN",
        ]
        assert any(
            evaluation.option.segments[0].legs[0].service_snapshot.train_number == "G531"
            for evaluation in compared.feasible
        )
        transfer_unverified = [
            evaluation
            for evaluation in compared.unverified
            if len(evaluation.option.segments[0].legs) == 2
            and evaluation.option.segments[0].legs[0].service_snapshot.train_number == "D901"
        ]
        assert transfer_unverified
        assert transfer_unverified[0].transfer_wait_minutes == 98
        assert any(
            issue.code is IssueCode.AVAILABILITY_UNKNOWN
            for issue in transfer_unverified[0].pending
        )
        assert any(
            issue.code is IssueCode.TRANSFER_WAIT_TOO_LONG
            for conflict in compared.conflicts
            for issue in conflict.conflicts
        )

        failing_direct = _segment_plan(
            passengers=1,
            seat_types=[SeatType.SECOND_CLASS],
            departure_after=sh_dt(25, 20, 0),
        )
        expanded = service.plan_trip(failing_direct)
        assert expanded.search_scope.expanded_segment_positions == [1]
        assert (
            expanded.search_scope.segments[0].expansion_reason
            is ExpansionReason.DIRECT_CANNOT_SATISFY_HARD_CONSTRAINTS
        )

        direct_only_result = service.plan_trip(failing_direct, direct_only=True)
        assert direct_only_result.search_scope.expanded_segment_positions == []
        assert direct_only_result.search_scope.coverage_mode is CoverageMode.DIRECT_ONLY
        assert direct_only_result.feasible == []
        assert any(
            gap.code is IssueCode.DIRECT_ONLY_UNAVAILABLE
            for gap in direct_only_result.coverage_gaps
        )
        assert any(
            issue.code is IssueCode.TIME_WINDOW_VIOLATION
            for conflict in direct_only_result.conflicts
            for issue in conflict.conflicts
        )
    finally:
        database.dispose()
