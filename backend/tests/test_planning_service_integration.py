from __future__ import annotations

from datetime import date

import pytest
from planning_service_support import FIXED_NOW, _segment_plan
from planning_support import budget, sh_dt

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.planning.enums import CoverageMode, ExpansionReason, IssueCode
from app.planning.service import PlanningService
from app.railway.enums import SeatType
from app.railway.seed import seed_simulated_railway
from app.trips.enums import BudgetScope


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
