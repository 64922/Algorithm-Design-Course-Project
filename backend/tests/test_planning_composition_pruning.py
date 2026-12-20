from __future__ import annotations

from datetime import UTC, date, datetime

from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    make_train,
    offer,
    sh_dt,
)

from app.core.time import to_utc
from app.planning.composition import compose_option_evaluations
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.service import PlanningService
from app.planning.transfer import (
    LocalTransferRelation,
    StationTransferPolicy,
    TransferHub,
)
from app.railway.enums import SeatType, TrainType
from app.railway.schemas import Train
from app.trips.enums import BudgetMode, BudgetScope, TripType
from app.trips.primitives import PlanConstraints


def _round_trip_plan(*, passengers: int = 1, hard_budget=None, min_stay_minutes: int | None = None):
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                min_stay_minutes=min_stay_minutes,
            ),
            make_segment(
                2,
                city_location("上海"),
                city_location("武汉"),
                date(2026, 12, 25),
            ),
        ],
        passengers=make_passengers(passengers),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=hard_budget,
    )


def _leg(
    origin_code: str,
    destination_code: str,
    departure_at: datetime,
    arrival_at: datetime,
    *,
    position: int = 1,
    train_number: str = "G1",
    price_fen: int | None = 10000,
    remaining: int | None = 5,
):
    return make_leg(
        origin_code,
        destination_code,
        departure_at,
        arrival_at,
        position=position,
        train_number=train_number,
        price_fen=price_fen,
        remaining=remaining,
    )


def test_prefix_prunes_cross_segment_time_order_and_min_stay_violations() -> None:
    plan = _round_trip_plan(min_stay_minutes=120)
    first_a = _leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), train_number="G1001")
    first_b = _leg("HKN", "AOH", sh_dt(25, 15, 0), sh_dt(25, 20, 0), train_number="G1002")
    second_c = _leg("AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 19, 0), train_number="G2001")
    second_d = _leg("AOH", "HKN", sh_dt(25, 16, 0), sh_dt(25, 21, 0), train_number="G2002")
    second_e = _leg("AOH", "HKN", sh_dt(25, 23, 0), sh_dt(26, 4, 0), train_number="G2003")
    evaluations = compose_option_evaluations(
        plan,
        {
            1: [[first_a], [first_b]],
            2: [[second_c], [second_d], [second_e]],
        },
        policy=StationTransferPolicy(),
    )
    pairs = {
        (evaluation.option.segments[0].legs[0].service_snapshot.train_number,
         evaluation.option.segments[1].legs[0].service_snapshot.train_number)
        for evaluation in evaluations
    }
    assert pairs == {("G1001", "G2002"), ("G1001", "G2003"), ("G1002", "G2003")}
    assert all(evaluation.verdict is OptionVerdict.FEASIBLE for evaluation in evaluations)
    conflict_codes = {
        issue.code for evaluation in evaluations for issue in evaluation.conflicts
    }
    assert IssueCode.SEGMENT_TIME_ORDER_INVALID not in conflict_codes
    assert IssueCode.MIN_STAY_NOT_SATISFIED not in conflict_codes


def test_prefix_pruning_does_not_drop_unknown_availability() -> None:
    plan = _round_trip_plan()
    first = _leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), train_number="G1001")
    second_valid = _leg(
        "AOH", "HKN", sh_dt(25, 16, 0), sh_dt(25, 21, 0), train_number="G2001"
    )
    second_unknown = _leg(
        "AOH",
        "HKN",
        sh_dt(25, 17, 0),
        sh_dt(25, 22, 0),
        train_number="G2002",
        remaining=None,
    )
    evaluations = compose_option_evaluations(
        plan,
        {1: [[first]], 2: [[second_valid], [second_unknown]]},
        policy=StationTransferPolicy(),
    )
    assert len(evaluations) == 2
    assert any(
        evaluation.option.segments[1].legs[0].service_snapshot.train_number == "G2002"
        and evaluation.verdict is OptionVerdict.UNVERIFIED
        for evaluation in evaluations
    )


def test_suffix_minimum_budget_prunes_prefix_and_keeps_exact_limit() -> None:
    plan = _round_trip_plan(hard_budget=budget(25000, BudgetScope.TRIP_TOTAL))
    first_expensive = _leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), train_number="G1001", price_fen=30000
    )
    first_cheap = _leg(
        "HKN", "AOH", sh_dt(25, 8, 0), sh_dt(25, 13, 30), train_number="G1002", price_fen=10000
    )
    second_expensive = _leg(
        "AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 20, 0), train_number="G2001", price_fen=20000
    )
    second_cheap = _leg(
        "AOH", "HKN", sh_dt(25, 15, 0), sh_dt(25, 21, 0), train_number="G2002", price_fen=5000
    )
    options = {
        1: [[first_expensive], [first_cheap]],
        2: [[second_expensive], [second_cheap]],
    }
    evaluations = compose_option_evaluations(plan, options, policy=StationTransferPolicy())
    first_numbers = {
        evaluation.option.segments[0].legs[0].service_snapshot.train_number
        for evaluation in evaluations
    }
    assert "G1001" not in first_numbers
    assert len(evaluations) == 2
    feasible = [item for item in evaluations if item.verdict is OptionVerdict.FEASIBLE]
    conflicts = [item for item in evaluations if item.verdict is OptionVerdict.CONFLICT]
    assert [item.total_price_fen for item in feasible] == [15000]
    assert [issue.code for item in conflicts for issue in item.conflicts] == [
        IssueCode.HARD_BUDGET_EXCEEDED
    ]

    exact_plan = _round_trip_plan(hard_budget=budget(15000, BudgetScope.TRIP_TOTAL))
    exact = compose_option_evaluations(
        exact_plan, options, policy=StationTransferPolicy()
    )
    assert any(
        item.verdict is OptionVerdict.FEASIBLE and item.total_price_fen == 15000
        for item in exact
    )


def test_unknown_price_is_not_used_for_budget_pruning() -> None:
    plan = _round_trip_plan(hard_budget=budget(12000, BudgetScope.TRIP_TOTAL))
    first_known = _leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), train_number="G1001", price_fen=10000
    )
    first_unknown = _leg(
        "HKN", "AOH", sh_dt(25, 8, 0), sh_dt(25, 13, 30), train_number="G1002", price_fen=None
    )
    second_known = _leg(
        "AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 20, 0), train_number="G2001", price_fen=5000
    )
    evaluations = compose_option_evaluations(
        plan,
        {1: [[first_known], [first_unknown]], 2: [[second_known]]},
        policy=StationTransferPolicy(),
    )
    numbers = {
        (evaluation.option.segments[0].legs[0].service_snapshot.train_number,
         evaluation.verdict)
        for evaluation in evaluations
    }
    assert ("G1002", OptionVerdict.UNVERIFIED) in numbers
    assert all(number != "G1001" for number, _verdict in numbers)
    assert {issue.code for item in evaluations for issue in item.pending} == {
        IssueCode.PRICE_UNKNOWN
    }

    unknown_second = _leg(
        "AOH", "HKN", sh_dt(25, 15, 0), sh_dt(25, 21, 0), train_number="G2002", price_fen=None
    )
    with_unknown_suffix = compose_option_evaluations(
        plan,
        {1: [[first_known]], 2: [[second_known], [unknown_second]]},
        policy=StationTransferPolicy(),
    )
    assert any(
        item.option.segments[1].legs[0].service_snapshot.train_number == "G2002"
        and item.verdict is OptionVerdict.UNVERIFIED
        for item in with_unknown_suffix
    )


def test_preferred_budget_and_segment_scope_pruning() -> None:
    first = _leg("HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000)
    second = _leg("AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 20, 0), price_fen=30000)
    preferred = _round_trip_plan().model_copy(
        update={
            "preferred_budget": budget(
                100, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED
            )
        }
    )
    both = compose_option_evaluations(
        preferred,
        {1: [[first]], 2: [[second]]},
        policy=StationTransferPolicy(),
    )
    assert len(both) == 1
    assert both[0].verdict is OptionVerdict.FEASIBLE

    segment_plan = _round_trip_plan(
        hard_budget=budget(10000, BudgetScope.SEGMENT_TOTAL)
    )
    first_over = _leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), train_number="G1001", price_fen=12000
    )
    first_ok = _leg(
        "HKN", "AOH", sh_dt(25, 8, 0), sh_dt(25, 13, 30), train_number="G1002", price_fen=5000
    )
    second_ok = _leg(
        "AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 20, 0), train_number="G2001", price_fen=9000
    )
    second_over = _leg(
        "AOH", "HKN", sh_dt(25, 15, 0), sh_dt(25, 21, 0), train_number="G2002", price_fen=15000
    )
    segment_evals = compose_option_evaluations(
        segment_plan,
        {1: [[first_over], [first_ok]], 2: [[second_ok], [second_over]]},
        policy=StationTransferPolicy(),
    )
    assert {
        (
            item.option.segments[0].legs[0].service_snapshot.train_number,
            item.option.segments[1].legs[0].service_snapshot.train_number,
            item.verdict,
        )
        for item in segment_evals
    } == {
        ("G1002", "G2001", OptionVerdict.FEASIBLE),
        ("G1002", "G2002", OptionVerdict.CONFLICT),
    }


class _CountingLookup:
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
            raise RuntimeError("lookup failed")
        return [
            train
            for train in self.routes.get((origin, destination), [])
            if to_utc(departure_from) <= to_utc(train.departure_at) < to_utc(departure_to)
        ]


def _train(number: str, origin: str, destination: str, dep: datetime, arr: datetime) -> Train:
    return make_train(
        number,
        origin,
        destination,
        dep,
        arr,
        seats=[offer(SeatType.SECOND_CLASS, 10000, 10)],
    )


def _three_segment_plan(*, direct_only: bool = True):
    return make_plan(
        [
            make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)),
            make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 25)),
            make_segment(3, city_location("武汉"), city_location("上海"), date(2026, 12, 25)),
        ],
        passengers=make_passengers(1),
        trip_type=TripType.MULTI_CITY,
        direct_only=direct_only,
    )


def test_plan_trip_reuses_queries_within_single_execution_only() -> None:
    routes = {
        ("武汉", "上海"): [
            _train("G1001", "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2))
        ],
        ("上海", "武汉"): [
            _train("G2001", "AOH", "HKN", sh_dt(25, 14, 0), sh_dt(25, 20, 0))
        ],
    }
    lookup = _CountingLookup(routes)
    service = PlanningService(railway=lookup, clock=lambda: datetime(2026, 12, 20, 2, tzinfo=UTC))
    plan = _three_segment_plan()
    result = service.plan_trip(plan)
    assert result.search_scope.coverage_mode.value == "DIRECT_ONLY"
    assert len(lookup.calls) == 2
    assert len(set(lookup.calls)) == 2
    assert [call[:2] for call in lookup.calls].count(("武汉", "上海")) == 1

    service.plan_trip(plan)
    assert len(lookup.calls) == 4
    assert len(set(lookup.calls)) == 2


def test_plan_trip_caches_failed_lookup_and_transfer_queries_within_execution() -> None:
    lookup = _CountingLookup({}, failures={("武汉", "上海")})
    clock = lambda: datetime(2026, 12, 20, 2, tzinfo=UTC)  # noqa: E731
    service = PlanningService(railway=lookup, clock=clock)
    plan = _three_segment_plan()
    result = service.plan_trip(plan)
    assert [call[:2] for call in lookup.calls].count(("武汉", "上海")) == 1
    assert any(gap.code is IssueCode.DATA_UNAVAILABLE for gap in result.coverage_gaps)
    assert len([call for call in lookup.calls if call[:2] == ("武汉", "上海")]) == 1

    class FixedRelation(LocalTransferRelation):
        def candidates(self, origin, destination):  # type: ignore[no-untyped-def]
            return [TransferHub(station_code="HKN", station_name="汉口", city="武汉")]

    class MixedLookup(_CountingLookup):
        def find_trains_between(self, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append((
                kwargs["origin"], kwargs["destination"],
                kwargs["departure_from"], kwargs["departure_to"],
            ))
            origin = kwargs["origin"]
            destination = kwargs["destination"]
            if origin == destination:
                return []
            return [_train("G3001", "HKN", "AOH", sh_dt(25, 8, 0), sh_dt(25, 12, 0))]

    mixed = MixedLookup({})
    transfer_service = PlanningService(
        railway=mixed,
        clock=clock,
        transfer_relation=FixedRelation(),
    )
    compare_plan = _three_segment_plan(direct_only=False)
    assert compare_plan.constraints == PlanConstraints(direct_only=False)
    transfer_service.plan_trip(compare_plan, compare_transfers=True)
    assert len(mixed.calls) == 6
    assert len(mixed.calls) == len(set(mixed.calls))
