from __future__ import annotations

from datetime import date

import pytest
from planning_support import (
    budget,
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)
from planning_support import single_option as _single_option

from app.planning.constraints import evaluate_option
from app.planning.enums import IssueCode, OptionVerdict
from app.planning.schemas import OptionSegment
from app.trips.enums import BudgetMode, BudgetScope


@pytest.mark.parametrize(
    ("scope", "limit", "expected_verdict"),
    [
        (BudgetScope.TRIP_TOTAL, 60000, OptionVerdict.FEASIBLE),
        (BudgetScope.TRIP_TOTAL, 59999, OptionVerdict.CONFLICT),
        (BudgetScope.TRIP_PER_PERSON, 30000, OptionVerdict.FEASIBLE),
        (BudgetScope.TRIP_PER_PERSON, 29999, OptionVerdict.CONFLICT),
        (BudgetScope.SEGMENT_TOTAL, 60000, OptionVerdict.FEASIBLE),
        (BudgetScope.SEGMENT_TOTAL, 59999, OptionVerdict.CONFLICT),
        (BudgetScope.SEGMENT_PER_PERSON, 30000, OptionVerdict.FEASIBLE),
        (BudgetScope.SEGMENT_PER_PERSON, 29999, OptionVerdict.CONFLICT),
    ],
)

def test_hard_budget_scopes_keep_exact_limit_and_exclude_strictly_over(
    scope: BudgetScope, limit: int, expected_verdict: OptionVerdict
) -> None:
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(limit, scope),
    )
    result = evaluate_option(plan, _single_option(leg)[1])
    assert result.verdict is expected_verdict
    if expected_verdict is OptionVerdict.CONFLICT:
        assert [issue.code for issue in result.conflicts] == [IssueCode.HARD_BUDGET_EXCEEDED]
        assert result.budget_assessments[0].excluded is True
        assert result.budget_assessments[0].within is False
        expected_actual = 60000 if scope in (
            BudgetScope.TRIP_TOTAL,
            BudgetScope.SEGMENT_TOTAL,
        ) else 30000
        assert result.budget_assessments[0].actual_fen == expected_actual
    else:
        assert result.conflicts == []
        assert result.budget_assessments[0].excluded is False
        assert result.budget_assessments[0].within is True
        assert "恰好" in result.budget_assessments[0].message or "预算" in (
            result.budget_assessments[0].message
        )


def test_segment_budget_scope_checks_named_or_each_segment_and_per_person_by_passenger() -> None:
    first = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    second = make_leg(
        "AOH", "HKN", sh_dt(27, 14, 30), sh_dt(27, 20, 0), price_fen=10000, remaining=5
    )
    segments = [
        make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25)),
        make_segment(2, city_location("上海"), city_location("武汉"), date(2026, 12, 27)),
    ]
    options = [
        OptionSegment(segment_position=1, legs=[first]),
        OptionSegment(segment_position=2, legs=[second]),
    ]
    from app.trips.enums import TripType

    plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(40000, BudgetScope.SEGMENT_TOTAL),
    )
    result = evaluate_option(plan, options)
    assert result.verdict is OptionVerdict.CONFLICT
    assert [(issue.code, issue.segment_position) for issue in result.conflicts] == [
        (IssueCode.HARD_BUDGET_EXCEEDED, 1)
    ]
    assert len(result.budget_assessments) == 2
    assert [item.segment_position for item in result.budget_assessments] == [1, 2]
    assert [item.actual_fen for item in result.budget_assessments] == [60000, 20000]

    per_person_plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(30000, BudgetScope.SEGMENT_PER_PERSON),
    )
    per_person = evaluate_option(per_person_plan, options)
    assert per_person.verdict is OptionVerdict.FEASIBLE
    assert [item.actual_fen for item in per_person.budget_assessments] == [30000, 10000]

    named_plan = make_plan(
        segments,
        passengers=make_passengers(2),
        trip_type=TripType.ROUND_TRIP,
        hard_budget=budget(20000, BudgetScope.SEGMENT_TOTAL, segment_position=2),
    )
    named = evaluate_option(named_plan, options)
    assert named.verdict is OptionVerdict.FEASIBLE
    assert len(named.budget_assessments) == 1
    assert named.budget_assessments[0].segment_position == 2


def test_preferred_budget_is_reported_but_never_excludes() -> None:
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 7, 38), sh_dt(25, 13, 2), price_fen=30000, remaining=5
    )
    plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(70000, BudgetScope.TRIP_TOTAL),
        preferred_budget=budget(50000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    result = evaluate_option(plan, _single_option(leg)[1])
    assert result.verdict is OptionVerdict.FEASIBLE
    assert result.conflicts == []
    preferred = [
        item
        for item in result.budget_assessments
        if item.budget.mode is BudgetMode.PREFERRED
    ]
    assert len(preferred) == 1
    assert preferred[0].actual_fen == 60000
    assert preferred[0].within is False
    assert preferred[0].excluded is False
    assert "偏好" in preferred[0].message and "不排除" in preferred[0].message

    within_plan = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        preferred_budget=budget(60000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    within = evaluate_option(within_plan, _single_option(leg)[1])
    assert within.verdict is OptionVerdict.FEASIBLE
    assert within.budget_assessments[0].within is True

    hard_exceeded = make_plan(
        [make_segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        passengers=make_passengers(2),
        hard_budget=budget(59999, BudgetScope.TRIP_TOTAL),
        preferred_budget=budget(100000, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
    )
    conflict = evaluate_option(hard_exceeded, _single_option(leg)[1])
    assert conflict.verdict is OptionVerdict.CONFLICT
    assert conflict.conflicts[0].code is IssueCode.HARD_BUDGET_EXCEEDED
