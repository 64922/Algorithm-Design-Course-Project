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
    make_train,
    offer,
    sh_dt,
)

from app.planning.enums import (
    IssueCode,
    OptionVerdict,
    RecommendationStatus,
    RelaxationKind,
    RelaxationUnit,
)
from app.planning.recommendation import recommend_trip_plan
from app.planning.search import SearchMode, search_options
from app.planning.service import PlanningService
from app.planning.transfer import StationTransferPolicy
from app.railway.enums import SeatType
from app.trips.enums import BudgetMode, BudgetScope, TripType


def _fixed_budget_plan():
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            ),
            make_segment(
                2,
                city_location("上海"),
                city_location("武汉"),
                date(2026, 12, 26),
            ),
        ],
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(90000, BudgetScope.TRIP_TOTAL),
    )


def _fixed_budget_options():
    outbound = [
        make_leg(
            "HKN",
            "AOH",
            sh_dt(25, 8 + index),
            sh_dt(25, 12 + index),
            train_number=number,
            price_fen=price,
            remaining=10,
        )
        for index, (number, price) in enumerate(
            [("G3361", 33600), ("D2811", 28100), ("G3691", 36900)]
        )
    ]
    inbound = [
        make_leg(
            "AOH",
            "HKN",
            sh_dt(26, 8 + index),
            sh_dt(26, 12 + index),
            train_number=number,
            price_fen=price,
            remaining=10,
        )
        for index, (number, price) in enumerate(
            [("G3362", 33600), ("D2812", 28100), ("G3692", 36900)]
        )
    ]
    return {1: [[leg] for leg in outbound], 2: [[leg] for leg in inbound]}


def _evaluations(plan, options):
    return search_options(
        plan,
        options,
        policy=StationTransferPolicy(),
        mode=SearchMode.P0,
    ).evaluations


def test_budget_900_fixed_sample_reports_minimum_224_yuan_without_modifying_plan() -> None:
    plan = _fixed_budget_plan()
    options = _fixed_budget_options()
    original_payload = plan.model_dump(mode="json")
    evaluations = _evaluations(plan, options)
    assert all(item.verdict is OptionVerdict.CONFLICT for item in evaluations)

    result = recommend_trip_plan(
        plan,
        evaluations,
        options_by_segment=options,
    )
    assert result.status is RecommendationStatus.NO_SOLUTION
    assert result.recommended == []
    assert result.relaxation is not None
    relaxation = result.relaxation
    assert relaxation.data_sufficient is True
    assert relaxation.minimum_budget_increment_fen == 22400
    assert relaxation.minimum_time_adjustment_minutes is None
    assert relaxation.budget_increment_display is not None
    assert "224" in relaxation.budget_increment_display
    assert "元" in relaxation.budget_increment_display
    assert len(relaxation.suggestions) >= 1
    suggestion = relaxation.suggestions[0]
    assert suggestion.changed_condition_count == 1
    assert len(suggestion.changes) == 1
    change = suggestion.changes[0]
    assert change.kind is RelaxationKind.INCREASE_BUDGET
    assert change.unit is RelaxationUnit.MONEY_FEN
    assert change.delta == 22400
    assert "224" in suggestion.message and "元" in suggestion.message
    assert suggestion.resulting_feasible_option_ids
    assert any("不自动修改" in note or "未修改" in note for note in relaxation.notes)
    assert plan.model_dump(mode="json") == original_payload
    assert plan.hard_budget is not None and plan.hard_budget.amount_fen == 90000
    assert any("不宣称全网最优" in note for note in result.notes)


def test_time_conflict_fixed_sample_reports_minimum_38_minutes_without_modifying_plan() -> None:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                arrival_before=sh_dt(25, 6, 30),
            )
        ],
        passengers=make_passengers(1),
    )
    leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 38),
        sh_dt(25, 7, 8),
        train_number="G3801",
        price_fen=10000,
    )
    options = {1: [[leg]]}
    evaluations = _evaluations(plan, options)
    assert evaluations[0].verdict is OptionVerdict.CONFLICT
    assert any(
        issue.code is IssueCode.TIME_WINDOW_VIOLATION
        for issue in evaluations[0].conflicts
    )
    original_bound = plan.segments[0].constraints.arrival_before

    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    assert result.status is RecommendationStatus.NO_SOLUTION
    relaxation = result.relaxation
    assert relaxation is not None
    assert relaxation.minimum_time_adjustment_minutes == 38
    assert relaxation.minimum_budget_increment_fen is None
    assert relaxation.time_adjustment_display == "38 分钟"
    suggestion = relaxation.suggestions[0]
    assert suggestion.changed_condition_count == 1
    change = suggestion.changes[0]
    assert change.kind is RelaxationKind.EXTEND_ARRIVAL_BEFORE
    assert change.unit is RelaxationUnit.MINUTES
    assert change.delta == 38
    assert "38 分钟" in suggestion.message
    assert change.previous_value == original_bound.isoformat()
    assert plan.segments[0].constraints.arrival_before == original_bound


def test_dual_relaxation_tries_pairs_after_single_failures_and_keeps_units_separate() -> None:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                arrival_before=sh_dt(25, 6, 30),
            )
        ],
        passengers=make_passengers(1),
        hard_budget=budget(90000, BudgetScope.TRIP_TOTAL),
    )
    leg = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 38),
        sh_dt(25, 7, 8),
        train_number="G3901",
        price_fen=112400,
    )
    options = {1: [[leg]]}
    evaluations = _evaluations(plan, options)
    codes = {issue.code for issue in evaluations[0].conflicts}
    assert {IssueCode.HARD_BUDGET_EXCEEDED, IssueCode.TIME_WINDOW_VIOLATION} <= codes

    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    assert result.status is RecommendationStatus.NO_SOLUTION
    relaxation = result.relaxation
    assert relaxation is not None
    assert relaxation.suggestions
    assert all(item.changed_condition_count == 2 for item in relaxation.suggestions)
    suggestion = relaxation.suggestions[0]
    by_kind = {change.kind: change for change in suggestion.changes}
    assert set(by_kind) == {
        RelaxationKind.INCREASE_BUDGET,
        RelaxationKind.EXTEND_ARRIVAL_BEFORE,
    }
    assert by_kind[RelaxationKind.INCREASE_BUDGET].delta == 22400
    assert by_kind[RelaxationKind.EXTEND_ARRIVAL_BEFORE].delta == 38
    assert relaxation.minimum_budget_increment_fen == 22400
    assert relaxation.minimum_time_adjustment_minutes == 38
    assert {change.unit for change in suggestion.changes} == {
        RelaxationUnit.MONEY_FEN,
        RelaxationUnit.MINUTES,
    }
    assert len(suggestion.unit_summaries) == 2
    money_lines = [line for line in suggestion.unit_summaries if "224" in line]
    time_lines = [line for line in suggestion.unit_summaries if "38 分钟" in line]
    assert money_lines and time_lines
    assert all(not ("224" in line and "38 分钟" in line) for line in suggestion.unit_summaries)
    assert any("不相加" in note for note in relaxation.notes)
    assert suggestion.resulting_feasible_option_ids


def test_single_relaxation_is_preferred_over_pair_when_one_condition_suffices() -> None:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                arrival_before=sh_dt(25, 6, 30),
            )
        ],
        passengers=make_passengers(1),
        hard_budget=budget(90000, BudgetScope.TRIP_TOTAL),
    )
    budget_only = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 0),
        sh_dt(25, 6, 20),
        train_number="G3902",
        price_fen=112400,
    )
    both = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 38),
        sh_dt(25, 7, 8),
        train_number="G3901",
        price_fen=140000,
    )
    options = {1: [[budget_only], [both]]}
    evaluations = _evaluations(plan, options)
    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    relaxation = result.relaxation
    assert relaxation is not None
    assert relaxation.suggestions
    assert all(item.changed_condition_count == 1 for item in relaxation.suggestions)
    assert relaxation.suggestions[0].changes[0].kind is RelaxationKind.INCREASE_BUDGET
    assert relaxation.minimum_budget_increment_fen == 22400
    assert relaxation.minimum_time_adjustment_minutes is None


def test_unknown_price_and_availability_are_insufficient_information_not_no_solution() -> None:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            )
        ],
        passengers=make_passengers(1),
    )
    unknown = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G9101",
        price_fen=None,
        remaining=None,
    )
    options = {1: [[unknown]]}
    evaluations = _evaluations(plan, options)
    assert evaluations[0].verdict is OptionVerdict.UNVERIFIED
    result = recommend_trip_plan(plan, evaluations, options_by_segment=options)
    assert result.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert result.recommended == []
    assert result.relaxation is None
    assert any("待核实" in gap for gap in result.information_gaps)
    assert all("无解" not in note for note in result.notes)


def _service_train(
    number: str,
    origin: str,
    destination: str,
    departure,
    arrival,
    *,
    price_fen: int | None,
    remaining: int | None = 10,
    seat_type: SeatType = SeatType.SECOND_CLASS,
):
    return make_train(
        number,
        origin,
        destination,
        departure,
        arrival,
        seats=[offer(seat_type, price_fen, remaining)],
    )


def test_service_populates_recommendation_and_preserves_existing_feasible_order() -> None:
    routes = {
        ("武汉", "上海"): [
            _service_train("G1", "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 11), price_fen=30000),
            _service_train("G2", "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 10), price_fen=20000),
            _service_train("G3", "HKN", "AOH", sh_dt(25, 10), sh_dt(25, 12), price_fen=10000),
        ]
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
    )
    result = service.plan_trip(plan)
    feasible_trains = [
        item.option.segments[0].legs[0].service_snapshot.train_number
        for item in result.feasible
    ]
    assert feasible_trains == ["G1", "G2", "G3"]
    assert result.recommendation is not None
    assert result.recommendation.status is RecommendationStatus.RECOMMENDED
    assert result.recommendation.recommended
    # 综合首选：G3 最低价且同分？耗时 120 分钟 vs G2 60 分钟；按五维统一评分计算后由统一口径选出。
    assert result.recommendation.recommended[0].evaluation.verdict is OptionVerdict.FEASIBLE


def test_service_budget_900_sample_computes_224_yuan_relaxation_after_p2_pruned() -> None:
    routes = {
        ("武汉", "上海"): [
            _service_train(
                "G3361", "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), price_fen=33600
            ),
            _service_train(
                "D2811", "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), price_fen=28100
            ),
            _service_train(
                "G3691", "HKN", "AOH", sh_dt(25, 10), sh_dt(25, 14), price_fen=36900
            ),
        ],
        ("上海", "武汉"): [
            _service_train(
                "G3362", "AOH", "HKN", sh_dt(26, 8), sh_dt(26, 12), price_fen=33600
            ),
            _service_train(
                "D2812", "AOH", "HKN", sh_dt(26, 9), sh_dt(26, 13), price_fen=28100
            ),
            _service_train(
                "G3692", "AOH", "HKN", sh_dt(26, 10), sh_dt(26, 14), price_fen=36900
            ),
        ],
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = _fixed_budget_plan()
    result = service.plan_trip(plan)
    assert result.feasible == []
    assert result.recommendation is not None
    assert result.recommendation.status is RecommendationStatus.NO_SOLUTION
    assert result.recommendation.relaxation is not None
    assert result.recommendation.relaxation.minimum_budget_increment_fen == 22400
    assert result.recommendation.relaxation.budget_increment_display is not None
    assert "224" in result.recommendation.relaxation.budget_increment_display


def test_service_query_failure_and_unknown_are_waiting_verification_not_no_solution() -> None:
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            )
        ],
        passengers=make_passengers(1),
    )
    failing = PlanningService(
        railway=FakeLookup({}, failures={("武汉", "上海")}),
        clock=lambda: FIXED_NOW,
    )
    failed = failing.plan_trip(plan)
    assert failed.feasible == []
    assert failed.conflicts == []
    assert failed.coverage_gaps
    assert failed.recommendation is not None
    assert failed.recommendation.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert failed.recommendation.relaxation is None
    assert failed.recommendation.recommended == []
    assert any("待核实" in gap for gap in failed.recommendation.information_gaps)

    unknown_plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                seat_types=[SeatType.BUSINESS_CLASS],
            )
        ],
        passengers=make_passengers(1),
    )
    unknown_routes = {
        ("武汉", "上海"): [
            _service_train(
                "G1022",
                "HKN",
                "AOH",
                sh_dt(25, 9),
                sh_dt(25, 13, 45),
                price_fen=None,
                remaining=None,
                seat_type=SeatType.BUSINESS_CLASS,
            )
        ]
    }
    unknown = PlanningService(
        railway=FakeLookup(unknown_routes), clock=lambda: FIXED_NOW
    ).plan_trip(unknown_plan)
    assert unknown.feasible == []
    assert unknown.conflicts == []
    assert len(unknown.unverified) == 1
    assert unknown.recommendation is not None
    assert unknown.recommendation.status is RecommendationStatus.INSUFFICIENT_INFORMATION
    assert unknown.recommendation.relaxation is None
    assert any("待核实" in gap for gap in unknown.recommendation.information_gaps)
    assert all("无解" not in note for note in unknown.recommendation.notes)


def test_service_single_segment_budget_conflict_relaxes_after_direct_evaluation() -> None:
    routes = {
        ("武汉", "上海"): [
            _service_train("G1", "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), price_fen=20000),
            _service_train("G2", "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 11), price_fen=30000),
        ]
    }
    service = PlanningService(railway=FakeLookup(routes), clock=lambda: FIXED_NOW)
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(1),
        hard_budget=budget(10000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.HARD),
    )
    result = service.plan_trip(plan)
    assert result.feasible == []
    assert result.recommendation is not None
    relaxation = result.recommendation.relaxation
    assert relaxation is not None
    assert relaxation.minimum_budget_increment_fen == 10000
    assert relaxation.suggestions
    assert relaxation.suggestions[0].changes[0].kind is RelaxationKind.INCREASE_BUDGET
