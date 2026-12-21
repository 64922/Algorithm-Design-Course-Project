from __future__ import annotations

from datetime import date

from planning_service_support import FIXED_NOW, FakeLookup
from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.constraints import evaluate_option
from app.planning.enums import (
    IssueCode,
    OptionVerdict,
    PreferenceProfile,
    RecommendationStatus,
    RecommendationTag,
    RelaxationKind,
)
from app.planning.recommendation import recommend_trip_plan
from app.planning.schemas import OptionSegment, RecommendationPreferences
from app.planning.search import SearchMode, search_options
from app.planning.service import PlanningService
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetScope, TripType


def _eval(plan, segments):
    return evaluate_option(plan, segments)


def test_cheapest_tie_breaks_by_comprehensive_score_and_profile_time_selects_best_front() -> None:
    plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(1),
    )
    slow_cheap = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G0001", price_fen=10000
    )
    fast_cheap = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 9), train_number="G9999", price_fen=10000
    )
    expensive_fast = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 8, 30), train_number="G5000", price_fen=20000
    )
    evaluations = [
        _eval(plan, [OptionSegment(segment_position=1, legs=[leg])])
        for leg in (slow_cheap, fast_cheap, expensive_fast)
    ]
    result = recommend_trip_plan(plan, evaluations)
    trains = [
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number
        for row in result.recommended
    ]
    assert trains == ["G9999", "G5000"]
    assert result.recommended[0].tags == [
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
    ]
    assert result.recommended[1].tags == [RecommendationTag.FASTEST]
    assert "G0001" not in trains

    tradeoff_plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(1),
    )
    cheap_slow = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 11), train_number="G1001", price_fen=10000
    )
    fast_expensive = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 9), train_number="G1003", price_fen=20000
    )
    tradeoff_evals = [
        _eval(tradeoff_plan, [OptionSegment(segment_position=1, legs=[leg])])
        for leg in (cheap_slow, fast_expensive)
    ]
    time_result = recommend_trip_plan(
        tradeoff_plan,
        tradeoff_evals,
        preferences=RecommendationPreferences(profile=PreferenceProfile.TIME),
    )
    assert time_result.profile is PreferenceProfile.TIME
    assert time_result.recommended[0].tags[0] is RecommendationTag.TIME
    assert (
        time_result.recommended[0].evaluation.option.segments[0]
        .legs[0].service_snapshot.train_number
        == "G1003"
    )
    assert {item.profile for item in time_result.profile_best} == set(PreferenceProfile)


def test_departure_after_and_min_stay_relaxations_use_existing_time_constraints() -> None:
    depart_plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                departure_after=sh_dt(25, 8, 0),
            )
        ],
        passengers=make_passengers(1),
    )
    early = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 22), sh_dt(25, 9), train_number="G4101", price_fen=10000
    )
    depart_result = recommend_trip_plan(
        depart_plan,
        [_eval(depart_plan, [OptionSegment(segment_position=1, legs=[early])])],
        options_by_segment={1: [[early]]},
        policy=StationTransferPolicy(),
    )
    assert depart_result.relaxation is not None
    assert depart_result.relaxation.minimum_time_adjustment_minutes == 38
    change = depart_result.relaxation.suggestions[0].changes[0]
    assert change.kind is RelaxationKind.ADVANCE_DEPARTURE_AFTER
    assert change.delta == 38

    stay_plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                min_stay_minutes=60,
            ),
            make_segment(
                2,
                city_location("上海"),
                city_location("武汉"),
                date(2026, 12, 25),
            ),
        ],
        passengers=make_passengers(1),
        trip_type=TripType.MULTI_CITY,
    )
    first = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G4201", price_fen=10000
    )
    second = make_leg(
        "AOH",
        "HKN",
        sh_dt(25, 10, 30),
        sh_dt(25, 12, 30),
        train_number="G4202",
        price_fen=10000,
    )
    option_segments = [
        OptionSegment(segment_position=1, legs=[first]),
        OptionSegment(segment_position=2, legs=[second]),
    ]
    stay_eval = _eval(stay_plan, option_segments)
    assert stay_eval.verdict is OptionVerdict.CONFLICT
    assert any(
        issue.code is IssueCode.MIN_STAY_NOT_SATISFIED for issue in stay_eval.conflicts
    )
    stay_result = recommend_trip_plan(
        stay_plan,
        [stay_eval],
        options_by_segment={1: [[first]], 2: [[second]]},
        policy=StationTransferPolicy(),
    )
    assert stay_result.relaxation is not None
    assert stay_result.relaxation.minimum_time_adjustment_minutes == 30
    stay_change = stay_result.relaxation.suggestions[0].changes[0]
    assert stay_change.kind is RelaxationKind.REDUCE_MIN_STAY
    assert stay_change.delta == 30
    assert stay_change.previous_value == "60"
    assert stay_change.relaxed_value == "30"


def test_per_person_budget_relaxation_reports_person_amount_not_total() -> None:
    plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(2),
        hard_budget=budget(50000, BudgetScope.TRIP_PER_PERSON),
    )
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G4301", price_fen=60000
    )
    options = {1: [[leg]]}
    evaluations = search_options(
        plan, options, policy=StationTransferPolicy(), mode=SearchMode.P0
    ).evaluations
    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    assert result.status is RecommendationStatus.NO_SOLUTION
    assert result.relaxation is not None
    assert result.relaxation.minimum_budget_increment_fen == 10000
    assert "100.00 元" in (result.relaxation.budget_increment_display or "")


def test_unrelaxable_conflict_reports_no_suggestion_and_keeps_plan() -> None:
    plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(2),
    )
    only_one = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G4401",
        price_fen=10000,
        remaining=1,
    )
    options = {1: [[only_one]]}
    evaluations = search_options(
        plan, options, policy=StationTransferPolicy(), mode=SearchMode.P0
    ).evaluations
    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    assert result.status is RecommendationStatus.NO_SOLUTION
    assert result.relaxation is not None
    assert result.relaxation.suggestions == []
    assert result.relaxation.minimum_budget_increment_fen is None
    assert result.relaxation.minimum_time_adjustment_minutes is None
    assert any("未找到" in note for note in result.relaxation.notes)
    assert plan.segments[0].legs == []
    assert plan.hard_budget is None


def test_without_candidate_tree_relaxation_is_inferred_and_marked_not_researched() -> None:
    plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(1),
        hard_budget=budget(20000, BudgetScope.TRIP_TOTAL),
    )
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G4501", price_fen=30000
    )
    evaluation = _eval(plan, [OptionSegment(segment_position=1, legs=[leg])])
    result = recommend_trip_plan(plan, [evaluation])
    assert result.status is RecommendationStatus.NO_SOLUTION
    assert result.relaxation is not None
    assert result.relaxation.minimum_budget_increment_fen == 10000
    assert any("未重新搜索复核" in note for note in result.relaxation.notes)


def test_service_coverage_gap_is_insufficient_information_not_no_solution() -> None:
    planner = PlanningService(
        railway=FakeLookup({}), clock=lambda: FIXED_NOW
    )
    plan = make_plan(
        [
            make_segment(
                1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)
            )
        ],
        passengers=make_passengers(1),
        direct_only=True,
    )
    result = planner.plan_trip(plan)
    assert result.feasible == []
    assert result.coverage_gaps
    assert result.recommendation is not None
    assert result.recommendation.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert result.recommendation.relaxation is None
    assert result.recommendation.information_gaps
    assert any(
        "待核实" in gap or "覆盖" in gap or "不可用" in gap or "无可用" in gap
        for gap in result.recommendation.information_gaps
    )
