from __future__ import annotations

import inspect
from datetime import date, timedelta

from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.composition import compose_option_evaluations
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import PlanningRequest
from app.planning.search import SearchMode, search_options, select_best
from app.planning.service import PlanningService
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetMode, BudgetScope, TripType


def _plan(
    *,
    passengers: int = 1,
    hard_budget=None,
    preferred_budget=None,
    min_stay: int | None = None,
    second_date: date = date(2026, 12, 25),
):
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                min_stay_minutes=min_stay,
            ),
            make_segment(2, city_location("上海"), city_location("武汉"), second_date),
        ],
        passengers=make_passengers(passengers),
        trip_type=TripType.MULTI_CITY,
        hard_budget=hard_budget,
        preferred_budget=preferred_budget,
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


def _assert_p0_p2_agree(plan, options, policy=None):
    resolved = policy or StationTransferPolicy()
    p0 = search_options(plan, options, policy=resolved, mode=SearchMode.P0)
    p2 = search_options(plan, options, policy=resolved, mode=SearchMode.P2)
    assert _feasible_trains(p0) == _feasible_trains(p2)
    assert select_best(p0.evaluations) == select_best(p2.evaluations)
    assert p2.metrics.visited_nodes <= p0.metrics.visited_nodes
    return p0, p2


def test_budget_scopes_strict_boundary_and_local_overrun() -> None:
    seg1_a = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=8000)
    seg1_b = _leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G1002", price=9000)
    seg2_a = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=7000)
    seg2_b = _leg("AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train="G2002", price=8000)
    options = {1: [[seg1_a], [seg1_b]], 2: [[seg2_a], [seg2_b]]}

    total_plan = _plan(hard_budget=budget(15000, BudgetScope.TRIP_TOTAL))
    p0, p2 = _assert_p0_p2_agree(total_plan, options)
    assert _feasible_trains(p2) == {("G1001", "G2001")}
    assert p2.metrics.visited_nodes == 4
    assert p0.metrics.visited_nodes == 7
    assert p2.metrics.pruned_branches == 1
    assert any(
        item.verdict is OptionVerdict.CONFLICT
        and _trains(item) == ("G1001", "G2002")
        for item in p2.evaluations
    )

    per_person_plan = _plan(
        passengers=2,
        hard_budget=budget(15000, BudgetScope.TRIP_PER_PERSON),
    )
    _, per_person_p2 = _assert_p0_p2_agree(per_person_plan, options)
    assert _feasible_trains(per_person_p2) == {("G1001", "G2001")}
    assert per_person_p2.metrics.pruned_branches == 1

    segment_total_plan = _plan(
        passengers=2,
        hard_budget=budget(10000, BudgetScope.SEGMENT_TOTAL),
    )
    seg1_ok = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=4000)
    seg1_over = _leg(
        "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G1002", price=6000
    )
    seg2_exact = _leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=5000
    )
    seg2_over = _leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train="G2002", price=7000
    )
    segment_options = {
        1: [[seg1_ok], [seg1_over]],
        2: [[seg2_exact], [seg2_over]],
    }
    _, segment_p2 = _assert_p0_p2_agree(segment_total_plan, segment_options)
    assert _feasible_trains(segment_p2) == {("G1001", "G2001")}
    assert any(
        item.verdict is OptionVerdict.CONFLICT
        and _trains(item) == ("G1001", "G2002")
        for item in segment_p2.evaluations
    )
    assert (("G1002", "G2001")) not in _feasible_trains(segment_p2)
    assert segment_p2.metrics.pruned_branches == 1

    target_segment_plan = _plan(
        passengers=2,
        hard_budget=budget(5000, BudgetScope.SEGMENT_PER_PERSON, segment_position=2),
    )
    seg1_any = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=12000)
    seg2_ok = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=4000)
    seg2_over = _leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train="G2002", price=6000
    )
    _, target_p2 = _assert_p0_p2_agree(
        target_segment_plan,
        {1: [[seg1_any]], 2: [[seg2_ok], [seg2_over]]},
    )
    assert _feasible_trains(target_p2) == {("G1001", "G2001")}
    # 只检查指定段的预算：超贵的第 1 段不受第 2 段预算剪枝影响。
    assert any(
        _trains(item) == ("G1001", "G2002") and item.verdict is OptionVerdict.CONFLICT
        for item in target_p2.evaluations
    )
    assert target_p2.metrics.pruned_branches == 0


def test_unknown_price_and_preferences_never_used_for_exclusion() -> None:
    known = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=12000)
    unknown = _leg(
        "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G1002", price=None, remaining=None
    )
    second = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=5000)
    unknown_plan = _plan(hard_budget=budget(10000, BudgetScope.TRIP_TOTAL))
    p0, p2 = _assert_p0_p2_agree(
        unknown_plan,
        {1: [[known], [unknown]], 2: [[second]]},
    )
    assert p2.metrics.pruned_branches == 1
    assert any(item.verdict is OptionVerdict.UNVERIFIED for item in p2.evaluations)
    assert all(_trains(item)[0] != "G1001" for item in p2.evaluations)
    assert any(item.verdict is OptionVerdict.CONFLICT for item in p0.evaluations)
    assert p2.evaluations and all(
        issue.code in {IssueCode.PRICE_UNKNOWN, IssueCode.AVAILABILITY_UNKNOWN}
        for item in p2.evaluations
        for issue in item.pending
    )

    first = _leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=9000)
    first_b = _leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G1002", price=9500)
    second_b = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2002", price=8500)
    preferred_plan = _plan(
        preferred_budget=budget(100, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED)
    )
    p0_pref, p2_pref = _assert_p0_p2_agree(
        preferred_plan,
        {1: [[first], [first_b]], 2: [[second], [second_b]]},
    )
    assert len(_feasible_trains(p0_pref)) == 4
    assert p2_pref.metrics.pruned_branches == 0
    assert p2_pref.metrics.visited_nodes == p0_pref.metrics.visited_nodes

    # 平均价会高估剩余最低费用（平均 5000 对比最低 1000），不得作为剪枝依据。
    average_plan = _plan(hard_budget=budget(5000, BudgetScope.TRIP_TOTAL))
    cheap_first = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G5001", price=1000
    )
    cheap_second = _leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G5101", price=1000
    )
    expensive_second = _leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train="G5102", price=9000
    )
    _, average_p2 = _assert_p0_p2_agree(
        average_plan,
        {1: [[cheap_first]], 2: [[cheap_second], [expensive_second]]},
    )
    assert _feasible_trains(average_p2) == {("G5001", "G5101")}
    assert average_p2.metrics.visited_nodes == 4
    assert average_p2.metrics.pruned_branches == 0


def test_transfer_window_boundaries_and_same_city_different_station_in_search() -> None:
    first = _leg("HKN", "NKH", sh_dt(25, 8), sh_dt(25, 10), train="G3101", price=6000)
    options_by_segment: dict[int, list[list]] = {1: [], 2: []}
    waits = {29: "G3201", 30: "G3202", 180: "G3203", 181: "G3204"}
    for minutes, number in waits.items():
        departure = sh_dt(25, 10) + timedelta(minutes=minutes)
        second = _leg(
            "NKH",
            "AOH",
            departure,
            departure + timedelta(hours=2),
            position=2,
            train=number,
            price=4000,
        )
        options_by_segment[1].append([first, second])
    mismatch_second = _leg(
        "NJH",
        "AOH",
        sh_dt(25, 11),
        sh_dt(25, 13),
        position=2,
        train="G3205",
        price=4000,
    )
    options_by_segment[1].append([first, mismatch_second])
    return_leg = _leg(
        "AOH", "HKN", sh_dt(25, 18), sh_dt(25, 22), train="G3301", price=5000
    )
    options_by_segment[2] = [[return_leg]]
    plan = _plan()
    p0, p2 = _assert_p0_p2_agree(plan, options_by_segment)
    feasible = [item for item in p2.evaluations if item.verdict is OptionVerdict.FEASIBLE]
    assert {item.transfer_wait_minutes for item in feasible} == {30, 180}
    assert len(feasible) == 2
    assert p2.metrics.pruned_branches == 3
    assert p2.metrics.visited_nodes < p0.metrics.visited_nodes
    p0_codes = {
        issue.code for item in p0.evaluations for issue in item.conflicts
    }
    assert IssueCode.TRANSFER_WAIT_TOO_SHORT in p0_codes
    assert IssueCode.TRANSFER_WAIT_TOO_LONG in p0_codes
    assert IssueCode.TRANSFER_STATION_MISMATCH in p0_codes


def test_cross_midnight_connection_and_min_stay_exact_boundary() -> None:
    early = _leg("HKN", "AOH", sh_dt(25, 12), sh_dt(25, 18), train="G1001", price=15000)
    late = _leg("HKN", "AOH", sh_dt(25, 21), sh_dt(26, 0, 20), train="G1002", price=12000)
    too_early = _leg("AOH", "HKN", sh_dt(26, 0, 40), sh_dt(26, 4, 40), train="G2001", price=8000)
    exact = _leg("AOH", "HKN", sh_dt(26, 0, 50), sh_dt(26, 4, 50), train="G2002", price=9000)
    later = _leg("AOH", "HKN", sh_dt(26, 6), sh_dt(26, 10), train="G2003", price=7000)
    plan = _plan(min_stay=30, second_date=date(2026, 12, 26))
    options = {1: [[early], [late]], 2: [[too_early], [exact], [later]]}
    p0, p2 = _assert_p0_p2_agree(plan, options)
    assert len(_feasible_trains(p2)) == 5
    best = select_best(p2.evaluations)
    assert best is not None
    assert _trains(best) == ("G1002", "G2003")
    assert any(
        item.verdict is OptionVerdict.CONFLICT
        and _trains(item) == ("G1002", "G2001")
        and any(
            issue.code is IssueCode.MIN_STAY_NOT_SATISFIED for issue in item.conflicts
        )
        for item in p0.evaluations
    )
    assert all(_trains(item) != ("G1002", "G2001") for item in p2.evaluations)
    assert p2.metrics.pruned_branches == 1

    exact_return = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 11), train="G4101", price=10000
    )
    stay_plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                min_stay_minutes=180,
            ),
            make_segment(
                2, city_location("上海"), city_location("武汉"), date(2026, 12, 25)
            ),
        ],
        passengers=make_passengers(1),
        trip_type=TripType.MULTI_CITY,
    )
    stay_exact = _leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G4201", price=9000
    )
    stay_short = _leg(
        "AOH", "HKN", sh_dt(25, 13, 59), sh_dt(25, 17, 59), train="G4202", price=9000
    )
    stay_p0, stay_p2 = _assert_p0_p2_agree(
        stay_plan,
        {1: [[exact_return]], 2: [[stay_short], [stay_exact]]},
    )
    assert _feasible_trains(stay_p2) == {("G4101", "G4201")}
    assert stay_p2.metrics.pruned_branches == 1
    assert any(
        issue.code is IssueCode.MIN_STAY_NOT_SATISFIED
        for item in stay_p0.evaluations
        for issue in item.conflicts
    )


def test_unknown_availability_is_retained_as_unverified_in_p2() -> None:
    unknown = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G1001", price=10000, remaining=None
    )
    second = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G2001", price=5000)
    p0, p2 = _assert_p0_p2_agree(
        _plan(),
        {1: [[unknown]], 2: [[second]]},
    )
    assert p2.metrics.pruned_branches == 0
    assert len(p2.evaluations) == 1
    assert p2.evaluations[0].verdict is OptionVerdict.UNVERIFIED
    assert any(
        issue.code is IssueCode.AVAILABILITY_UNKNOWN
        for issue in p2.evaluations[0].pending
    )
    assert p0.evaluations[0].verdict is OptionVerdict.UNVERIFIED


def test_production_planning_reuses_p2_without_mode_selector() -> None:
    assert set(PlanningRequest.model_fields) == {
        "plan",
        "direct_only",
        "compare_transfers",
        "preferences",
    }
    service_parameters = set(inspect.signature(PlanningService.plan_trip).parameters)
    assert "mode" not in service_parameters and "algorithm" not in service_parameters

    plan = _plan(passengers=3)
    insufficient = _leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train="G3001", remaining=2
    )
    sufficient = _leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train="G3002")
    second = _leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train="G4001")
    options = {1: [[insufficient], [sufficient]], 2: [[second]]}
    composed = compose_option_evaluations(plan, options, policy=StationTransferPolicy())
    p2 = search_options(
        plan, options, policy=StationTransferPolicy(), mode=SearchMode.P2
    )
    p0 = search_options(
        plan, options, policy=StationTransferPolicy(), mode=SearchMode.P0
    )
    assert [item.model_dump() for item in composed] == [
        item.model_dump() for item in p2.evaluations
    ]
    assert len(composed) < len(p0.evaluations)
