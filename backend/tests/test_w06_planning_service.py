from __future__ import annotations

from datetime import date, datetime, time

from planning_service_support import FIXED_NOW, FakeLookup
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

from app.agent.tool_schemas import PlanTripInput
from app.planning.constraints import evaluate_option
from app.planning.enums import (
    ConditionKind,
    OptionVerdict,
    PreferenceProfile,
    RecommendationStatus,
)
from app.planning.recommendation import recommend_trip_plan
from app.planning.schemas import (
    OptionSegment,
    PlanningRequest,
    RecommendationPreferences,
)
from app.planning.service import PlanningService
from app.railway.enums import SeatType, TrainType
from app.trips.enums import BudgetMode, BudgetScope


def _train(number: str, dep: datetime, arr: datetime, price: int):
    return make_train(
        number,
        "HKN",
        "AOH",
        dep,
        arr,
        seats=[offer(SeatType.SECOND_CLASS, price, 10)],
    )


def _tradeoff_service() -> tuple[PlanningService, object]:
    routes = {
        ("武汉", "上海"): [
            _train("G1", sh_dt(25, 8), sh_dt(25, 11), 30000),
            _train("G2", sh_dt(25, 9), sh_dt(25, 10), 20000),
            _train("G3", sh_dt(25, 10), sh_dt(25, 12), 10000),
        ]
    }
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    return PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW), plan


def _primary_train(result) -> str:
    assert result.recommendation is not None
    row = result.recommendation.recommended[0]
    return row.evaluation.option.segments[0].legs[0].service_snapshot.train_number


def test_service_reaches_four_profiles_and_soft_preferences_via_plan_request() -> None:
    service, plan = _tradeoff_service()
    for profile in PreferenceProfile:
        result = service.plan_trip(
            plan, preferences=RecommendationPreferences(profile=profile)
        )
        assert result.recommendation is not None
        assert result.recommendation.profile is profile
        assert result.recommendation.recommended[0].tags[0].value == profile.value
    economy = service.plan_trip(
        plan, preferences=RecommendationPreferences(profile=PreferenceProfile.ECONOMY)
    )
    assert _primary_train(economy) == "G3"
    fastest = service.plan_trip(
        plan, preferences=RecommendationPreferences(profile=PreferenceProfile.TIME)
    )
    assert _primary_train(fastest) == "G2"

    request = PlanningRequest(
        plan=plan,
        preferences=RecommendationPreferences(profile=PreferenceProfile.ECONOMY),
    )
    asserted = service.plan_request(request)
    assert asserted.recommendation is not None
    assert asserted.recommendation.profile is PreferenceProfile.ECONOMY
    assert _primary_train(asserted) == "G3"

    soft = RecommendationPreferences(
        profile=PreferenceProfile.TIME,
        preferred_departure_window_start=time(8, 0),
        preferred_departure_window_end=time(8, 30),
        preferred_train_types=[TrainType.G],
        preferred_seat_types=[SeatType.SECOND_CLASS],
    )
    soft_result = service.plan_trip(plan, preferences=soft)
    assert soft_result.recommendation is not None
    conditions = soft_result.recommendation.recommended[0].conditions
    assert any(item.kind is ConditionKind.SOFT_TIME_WINDOW for item in conditions)
    assert any(item.kind is ConditionKind.SOFT_TRAIN_SEAT for item in conditions)
    assert soft_result.recommendation.profile is PreferenceProfile.TIME
    assert "preferences" not in PlanTripInput.model_fields


def test_recommendation_empty_evaluations_distinguish_missing_tree_and_pruned_tree() -> None:
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10),
        train_number="G1", price_fen=10000,
    )
    no_tree = recommend_trip_plan(plan, [], options_by_segment={1: []})
    assert no_tree.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert no_tree.relaxation is None
    assert no_tree.information_gaps
    with_tree = recommend_trip_plan(plan, [], options_by_segment={1: [[leg]]})
    assert with_tree.status is RecommendationStatus.NO_SOLUTION
    assert with_tree.relaxation is not None
    assert with_tree.information_gaps == []


def test_direct_only_unavailable_conflict_is_no_solution_with_relaxation() -> None:
    routes = {
        ("武汉", "上海"): [
            make_train(
                "G1", "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10),
                seats=[offer(SeatType.SECOND_CLASS, 20000, 10)],
            )
        ]
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
        hard_budget=budget(10000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.HARD),
        direct_only=True,
    )
    result = service.plan_trip(plan)
    assert result.feasible == []
    assert any(gap.code.value == "DIRECT_ONLY_UNAVAILABLE" for gap in result.coverage_gaps)
    assert result.recommendation is not None
    assert result.recommendation.status is RecommendationStatus.NO_SOLUTION
    assert result.recommendation.information_gaps == []
    assert result.recommendation.relaxation is not None
    assert result.recommendation.relaxation.minimum_budget_increment_fen == 10000
    assert result.recommendation.relaxation.suggestions


def test_unrelaxable_no_solution_has_no_information_gap_message() -> None:
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
    )
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10),
        train_number="G1", price_fen=10000, remaining=1,
    )
    evaluation = evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])
    assert evaluation.verdict is OptionVerdict.CONFLICT
    result = recommend_trip_plan(
        plan, [evaluation], options_by_segment={1: [[leg]]}
    )
    assert result.status is RecommendationStatus.NO_SOLUTION
    assert result.information_gaps == []
    assert result.relaxation is not None
    assert result.relaxation.suggestions == []
