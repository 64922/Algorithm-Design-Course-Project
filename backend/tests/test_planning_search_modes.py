from __future__ import annotations

from datetime import date

from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.enums import IssueCode, OptionVerdict
from app.planning.search import (
    SearchMode,
    default_rank_key,
    option_signature,
    search_options,
    select_best,
)
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetScope, TripType


def _two_segment_plan(*, passengers: int = 1, hard_budget=None, min_stay=None):
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                min_stay_minutes=min_stay,
            ),
            make_segment(
                2,
                city_location("上海"),
                city_location("武汉"),
                date(2026, 12, 25),
            ),
        ],
        passengers=make_passengers(passengers),
        trip_type=TripType.MULTI_CITY,
        hard_budget=hard_budget,
    )


def _leg(
    origin: str,
    destination: str,
    departure,
    arrival,
    *,
    position: int = 1,
    train: str = "G1",
    price: int | None = 10000,
    remaining: int | None = 5,
):
    return make_leg(
        origin,
        destination,
        departure,
        arrival,
        position=position,
        train_number=train,
        price_fen=price,
        remaining=remaining,
    )


def _option_ids(outcome) -> set[str]:
    return {
        str(item.option.option_id)
        for item in outcome.evaluations
        if item.verdict is OptionVerdict.FEASIBLE
    }


def _trains(evaluation) -> tuple[str, ...]:
    return tuple(
        leg.service_snapshot.train_number
        for segment in evaluation.option.segments
        for leg in segment.legs
    )


def _feasible_trains(outcome) -> set[tuple[str, ...]]:
    return {
        _trains(item)
        for item in outcome.evaluations
        if item.verdict is OptionVerdict.FEASIBLE
    }


def test_p0_p1_p2_share_feasible_set_and_best_on_small_tree() -> None:
    plan = _two_segment_plan()
    first_ok = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001")
    first_expensive = _leg(
        "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G1002", price=30000
    )
    second_ok = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001")
    second_early = _leg("AOH", "HKN", sh_dt(25, 7), sh_dt(25, 11), train="G2002")
    options = {
        1: [[first_ok], [first_expensive]],
        2: [[second_ok], [second_early]],
    }
    policy = StationTransferPolicy()
    p0 = search_options(plan, options, policy=policy, mode=SearchMode.P0)
    p1 = search_options(plan, options, policy=policy, mode=SearchMode.P1)
    p2 = search_options(plan, options, policy=policy, mode=SearchMode.P2)

    assert _option_ids(p0) == _option_ids(p2)
    assert p0.metrics.visited_nodes == 7
    assert p0.metrics.pruned_branches == 0
    assert p2.metrics.visited_nodes < p0.metrics.visited_nodes
    assert p2.metrics.pruned_branches > 0
    assert select_best(p0.evaluations) == select_best(p2.evaluations)
    assert select_best(p1.evaluations) == select_best(p0.evaluations)
    for evaluation in p2.evaluations:
        if evaluation.verdict is OptionVerdict.FEASIBLE:
            assert evaluation.conflicts == []


def test_greedy_fails_counterexample_where_p0_and_p2_find_solution() -> None:
    plan = _two_segment_plan(hard_budget=budget(35000, BudgetScope.TRIP_TOTAL))
    first_cheap_late = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 20), train="G1101", price=10000
    )
    first_fast_early = _leg(
        "HKN", "AOH", sh_dt(25, 7), sh_dt(25, 9), train="G1102", price=15000
    )
    second_cheap = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2101", price=10000)
    second_late_expensive = _leg(
        "AOH", "HKN", sh_dt(25, 21), sh_dt(25, 23), train="G2102", price=40000
    )
    options = {
        1: [[first_cheap_late], [first_fast_early]],
        2: [[second_cheap], [second_late_expensive]],
    }
    policy = StationTransferPolicy()
    p0 = search_options(plan, options, policy=policy, mode=SearchMode.P0)
    p1 = search_options(plan, options, policy=policy, mode=SearchMode.P1)
    p2 = search_options(plan, options, policy=policy, mode=SearchMode.P2)

    assert _feasible_trains(p0) == {("G1102", "G2101")}
    assert _feasible_trains(p2) == _feasible_trains(p0)
    assert _feasible_trains(p1) == set()
    assert len(p1.evaluations) == 1
    assert p1.evaluations[0].verdict is OptionVerdict.CONFLICT
    assert any(
        issue.code is IssueCode.HARD_BUDGET_EXCEEDED
        for issue in p1.evaluations[0].conflicts
    )
    assert select_best(p0.evaluations) is not None
    assert select_best(p1.evaluations) is None


def test_locked_segment_keeps_original_option_only() -> None:
    locked = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=10000)
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                legs=[locked],
            ),
            make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 25)),
        ],
        passengers=make_passengers(1),
        trip_type=TripType.MULTI_CITY,
        hard_budget=budget(16000, BudgetScope.TRIP_TOTAL),
    )
    cheaper_alt = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1000", price=1000)
    second_cheap = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=5000)
    second_expensive = _leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train="G2002", price=9000
    )
    options = {1: [[cheaper_alt]], 2: [[second_cheap], [second_expensive]]}
    policy = StationTransferPolicy()

    for mode in (SearchMode.P0, SearchMode.P1, SearchMode.P2):
        outcome = search_options(plan, options, policy=policy, mode=mode)
        assert outcome.locked_positions == (1,)
        assert outcome.evaluations
        assert all(_trains(item)[0] == "G1001" for item in outcome.evaluations)
        assert _feasible_trains(outcome) == {("G1001", "G2001")}


def test_prefix_hard_conflicts_pruned_early_while_leaf_conflicts_remain_reported() -> None:
    plan = _two_segment_plan(passengers=3)
    insufficient = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G3001", remaining=2
    )
    sufficient = _leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G3002")
    second = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G4001")
    options = {1: [[insufficient], [sufficient]], 2: [[second]]}
    policy = StationTransferPolicy()

    p0 = search_options(plan, options, policy=policy, mode=SearchMode.P0)
    p2 = search_options(plan, options, policy=policy, mode=SearchMode.P2)
    assert _option_ids(p0) == _option_ids(p2)
    assert {
        _trains(item)
        for item in p2.evaluations
        if item.verdict is OptionVerdict.FEASIBLE
    } == {("G3002", "G4001")}
    assert not any(
        _trains(item)[0] == "G3001" and item.verdict is OptionVerdict.CONFLICT
        for item in p2.evaluations
    )
    assert any(
        _trains(item)[0] == "G3001" and item.verdict is OptionVerdict.CONFLICT
        for item in p0.evaluations
    )
    assert p2.metrics.visited_nodes < p0.metrics.visited_nodes

    single_plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(3),
    )
    leaf_conflict = search_options(
        single_plan,
        {1: [[insufficient]]},
        policy=policy,
        mode=SearchMode.P2,
    )
    assert len(leaf_conflict.evaluations) == 1
    assert leaf_conflict.evaluations[0].verdict is OptionVerdict.CONFLICT
    assert any(
        issue.code is IssueCode.INSUFFICIENT_AVAILABILITY
        for issue in leaf_conflict.evaluations[0].conflicts
    )


def test_select_best_is_deterministic_under_ties_and_injected_rank() -> None:
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    first = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train="G9001", price=10000)
    second = _leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 11), train="G9002", price=10000)
    outcome = search_options(
        plan,
        {1: [[first], [second]]},
        policy=StationTransferPolicy(),
        mode=SearchMode.P2,
    )
    best = select_best(outcome.evaluations)
    assert best is not None
    assert _trains(best) == ("G9001",)
    assert default_rank_key(best) == (10000, 120)
    assert option_signature(best.option)[0][0][2] == "G9001"
    injected = select_best(
        outcome.evaluations,
        rank_key=lambda evaluation: (0,)
        if option_signature(evaluation.option)[0][0][2] == "G9002"
        else (1,),
    )
    assert injected is not None
    assert _trains(injected) == ("G9002",)
    assert select_best(outcome.evaluations, rank_key=lambda _evaluation: (0,)) is best
