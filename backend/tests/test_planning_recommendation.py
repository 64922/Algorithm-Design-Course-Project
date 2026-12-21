from __future__ import annotations

from datetime import date, time

import pytest
from planning_support import (
    city_location,
    make_leg,
    make_passengers,
    make_plan,
    make_segment,
    sh_dt,
)

from app.planning.constraints import evaluate_option
from app.planning.enums import (
    PreferenceProfile,
    RecommendationStatus,
    RecommendationTag,
    ScoreDimension,
)
from app.planning.recommendation import PROFILE_WEIGHTS, recommend_trip_plan
from app.planning.schemas import OptionSegment, RecommendationPreferences
from app.planning.scoring import score_feasible_options
from app.railway.enums import SeatType


def _single_plan(*, passengers: int = 1, **segment_kwargs):
    return make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
                **segment_kwargs,
            )
        ],
        passengers=make_passengers(passengers),
    )


def _eval_leg(plan, leg):
    return evaluate_option(plan, [OptionSegment(segment_position=1, legs=[leg])])


def _three_tradeoff_options(plan):
    cheap_slow = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 11),
        train_number="G1001",
        price_fen=10000,
    )
    middle = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G1002",
        price_fen=20000,
    )
    fast_expensive = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 9),
        train_number="G1003",
        price_fen=30000,
    )
    evaluations = [
        _eval_leg(plan, cheap_slow),
        _eval_leg(plan, middle),
        _eval_leg(plan, fast_expensive),
    ]
    assert all(item.verdict.value == "FEASIBLE" for item in evaluations)
    return evaluations


def test_profile_weights_match_confirmed_table_and_sum_to_100() -> None:
    assert PROFILE_WEIGHTS[PreferenceProfile.COMPREHENSIVE] == {
        ScoreDimension.PRICE: 35,
        ScoreDimension.DURATION: 30,
        ScoreDimension.TIME_MATCH: 15,
        ScoreDimension.TRANSFER_CONVENIENCE: 15,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    }
    assert PROFILE_WEIGHTS[PreferenceProfile.ECONOMY] == {
        ScoreDimension.PRICE: 60,
        ScoreDimension.DURATION: 15,
        ScoreDimension.TIME_MATCH: 10,
        ScoreDimension.TRANSFER_CONVENIENCE: 10,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    }
    assert PROFILE_WEIGHTS[PreferenceProfile.TIME] == {
        ScoreDimension.PRICE: 15,
        ScoreDimension.DURATION: 55,
        ScoreDimension.TIME_MATCH: 15,
        ScoreDimension.TRANSFER_CONVENIENCE: 10,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    }
    assert PROFILE_WEIGHTS[PreferenceProfile.COMFORT] == {
        ScoreDimension.PRICE: 20,
        ScoreDimension.DURATION: 20,
        ScoreDimension.TIME_MATCH: 20,
        ScoreDimension.TRANSFER_CONVENIENCE: 25,
        ScoreDimension.TRAIN_SEAT_MATCH: 15,
    }
    for weights in PROFILE_WEIGHTS.values():
        assert list(weights) == list(ScoreDimension)
        assert sum(weights.values()) == 100


def test_reverse_normalization_four_profiles_and_recommendation_details() -> None:
    plan = _single_plan()
    evaluations = _three_tradeoff_options(plan)
    result = recommend_trip_plan(plan, evaluations)

    assert result.status is RecommendationStatus.RECOMMENDED
    assert result.profile is PreferenceProfile.COMPREHENSIVE
    assert result.feasible_count == 3
    assert result.optimality_claim == "NOT_GLOBAL_OPTIMUM"
    assert "不宣称全网最优" in result.disclaimer
    assert len(result.recommended) == 3

    by_train = {
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number: row
        for row in result.recommended
    }
    recommended_trains = [
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number
        for row in result.recommended
    ]
    assert recommended_trains == ["G1001", "G1003", "G1002"]

    # 独立手算：价格效用 G1001=1, G1002=0.5, G1003=0；耗时 180/120/60 分钟 =>
    # 耗时效用 G1001=0, G1002=0.5, G1003=1；未表达时间/换乘/车型席别偏好均不扣分。
    expected_scores = {
        "G1001": {
            PreferenceProfile.COMPREHENSIVE: 70.0,
            PreferenceProfile.ECONOMY: 85.0,
            PreferenceProfile.TIME: 45.0,
            PreferenceProfile.COMFORT: 80.0,
        },
        "G1002": {
            PreferenceProfile.COMPREHENSIVE: 67.5,
            PreferenceProfile.ECONOMY: 62.5,
            PreferenceProfile.TIME: 65.0,
            PreferenceProfile.COMFORT: 80.0,
        },
        "G1003": {
            PreferenceProfile.COMPREHENSIVE: 65.0,
            PreferenceProfile.ECONOMY: 40.0,
            PreferenceProfile.TIME: 85.0,
            PreferenceProfile.COMFORT: 80.0,
        },
    }
    expected_utilities = {
        "G1001": {
            ScoreDimension.PRICE: 1.0,
            ScoreDimension.DURATION: 0.0,
        },
        "G1002": {
            ScoreDimension.PRICE: 0.5,
            ScoreDimension.DURATION: 0.5,
        },
        "G1003": {
            ScoreDimension.PRICE: 0.0,
            ScoreDimension.DURATION: 1.0,
        },
    }
    for train, expected in expected_scores.items():
        row = by_train[train]
        assert [item.profile for item in row.score_breakdowns] == list(PreferenceProfile)
        for breakdown in row.score_breakdowns:
            assert breakdown.total_score == pytest.approx(
                expected[breakdown.profile]
            )
            dims = {item.dimension: item for item in breakdown.dimensions}
            assert list(dims) == list(ScoreDimension)
            assert dims[ScoreDimension.PRICE].utility == pytest.approx(
                expected_utilities[train][ScoreDimension.PRICE]
            )
            assert dims[ScoreDimension.DURATION].utility == pytest.approx(
                expected_utilities[train][ScoreDimension.DURATION]
            )
            assert dims[ScoreDimension.TIME_MATCH].utility == 1.0
            assert dims[ScoreDimension.TRANSFER_CONVENIENCE].utility == 1.0
            assert dims[ScoreDimension.TRAIN_SEAT_MATCH].utility == 1.0
            assert sum(item.weighted_points for item in breakdown.dimensions) == pytest.approx(
                breakdown.total_score
            )
            ranges = {item.dimension: item for item in breakdown.normalization_ranges}
            assert ranges[ScoreDimension.PRICE].min_value == 10000
            assert ranges[ScoreDimension.PRICE].max_value == 30000
            assert ranges[ScoreDimension.PRICE].constant is False
            assert ranges[ScoreDimension.DURATION].min_value == 60
            assert ranges[ScoreDimension.DURATION].max_value == 180

    # 综合首选中非支配集最高分；G1001 同时是实际最低价，标签与理由合并。
    primary = by_train["G1001"]
    assert primary.tags == [
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
    ]
    assert {reason.code for reason in primary.reasons} == {
        "PRIMARY_PROFILE",
        "CHEAPEST",
    }
    assert len(primary.reasons) == 2
    assert primary.price_difference_fen == 0
    assert primary.duration_difference_minutes == 0

    fastest = by_train["G1003"]
    assert fastest.tags == [RecommendationTag.FASTEST]
    assert fastest.price_difference_fen == 20000
    assert fastest.duration_difference_minutes == -120
    assert fastest.reasons[0].code == "FASTEST"
    assert "20000" in fastest.reasons[0].message or "200" in fastest.reasons[0].message
    assert "120" in fastest.reasons[0].message

    alternative = by_train["G1002"]
    assert alternative.tags == [RecommendationTag.ALTERNATIVE]
    assert alternative.price_difference_fen == 10000
    assert alternative.duration_difference_minutes == -60

    assert result.pareto_option_ids == [row.option_id for row in (
        by_train["G1001"],
        by_train["G1002"],
        by_train["G1003"],
    )]
    profile_best = {item.profile: item for item in result.profile_best}
    assert profile_best[PreferenceProfile.COMPREHENSIVE].option_id == primary.option_id
    assert profile_best[PreferenceProfile.ECONOMY].option_id == primary.option_id
    assert profile_best[PreferenceProfile.TIME].option_id == fastest.option_id
    assert profile_best[PreferenceProfile.COMFORT].total_score == pytest.approx(80.0)

    # 适用条件可追溯到实际车次与未表达偏好不扣分。
    assert primary.conditions
    assert all(condition.matched for condition in primary.conditions)
    for row in result.recommended:
        assert any("不扣分" in item.explanation for item in row.score_breakdowns[0].dimensions)


def test_constant_metrics_have_no_division_by_zero_and_stable_ties() -> None:
    plan = _single_plan()
    first = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G9001", price_fen=10000
    )
    second = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G9002", price_fen=10000
    )
    evaluations = [_eval_leg(plan, second), _eval_leg(plan, first)]
    result = recommend_trip_plan(plan, evaluations)

    row = result.recommended[0]
    assert row.evaluation.option.segments[0].legs[0].service_snapshot.train_number == "G9001"
    for breakdown in row.score_breakdowns:
        assert breakdown.total_score == pytest.approx(100.0)
        for dim in breakdown.dimensions:
            assert dim.utility == 1.0
        ranges = {item.dimension: item for item in breakdown.normalization_ranges}
        assert ranges[ScoreDimension.PRICE].constant is True
        assert ranges[ScoreDimension.DURATION].constant is True
    assert row.tags == [
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
        RecommendationTag.FASTEST,
    ]
    assert result.recommended[0].option_id == evaluations[1].option.option_id


def test_dominated_option_is_excluded_from_pareto_and_alternatives() -> None:
    plan = _single_plan()
    cheap = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G8001", price_fen=10000
    )
    dominated = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 11), train_number="G8002", price_fen=15000
    )
    fast_expensive = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 9), train_number="G8003", price_fen=20000
    )
    evaluations = [
        _eval_leg(plan, cheap),
        _eval_leg(plan, dominated),
        _eval_leg(plan, fast_expensive),
    ]
    result = recommend_trip_plan(plan, evaluations)
    trains = [
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number
        for row in result.recommended
    ]
    assert "G8002" not in trains
    assert "G8002" not in {str(option_id) for option_id in result.pareto_option_ids}
    assert len(result.pareto_option_ids) == 2
    # 被支配的 G8002 不进入非支配集；最低价与最快独立求得，分别保留 G8001 与 G8003。
    assert trains == ["G8001", "G8003"]
    assert result.recommended[0].tags == [
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
    ]
    assert result.recommended[1].tags == [RecommendationTag.FASTEST]
    assert result.feasible_count == 3


def test_single_option_merges_tags_and_keeps_one_row() -> None:
    plan = _single_plan()
    only = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G7001", price_fen=12300
    )
    result = recommend_trip_plan(plan, [_eval_leg(plan, only)])
    assert len(result.recommended) == 1
    row = result.recommended[0]
    assert row.tags == [
        RecommendationTag.COMPREHENSIVE,
        RecommendationTag.CHEAPEST,
        RecommendationTag.FASTEST,
    ]
    assert len(row.reasons) == 3
    assert row.score_breakdowns[0].total_score == pytest.approx(100.0)


def test_expressed_soft_preferences_are_traceable_and_missing_preferences_do_not_deduct() -> None:
    plan = _single_plan()
    morning = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 8, 30),
        sh_dt(25, 10, 0),
        train_number="G6001",
        seat_type=SeatType.SECOND_CLASS,
        price_fen=10000,
    )
    noon = make_leg(
        "HKN",
        "AOH",
        sh_dt(25, 12, 0),
        sh_dt(25, 13, 30),
        train_number="G6002",
        seat_type=SeatType.FIRST_CLASS,
        price_fen=15000,
    )
    evaluations = [_eval_leg(plan, morning), _eval_leg(plan, noon)]
    plain = recommend_trip_plan(plan, evaluations)
    plain_rows = {
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number: row
        for row in plain.recommended
    }
    for row in plain_rows.values():
        dims = {
            item.dimension: item
            for item in row.score_breakdowns[0].dimensions
        }
        assert dims[ScoreDimension.TIME_MATCH].utility == 1.0
        assert dims[ScoreDimension.TRAIN_SEAT_MATCH].utility == 1.0

    preferences = RecommendationPreferences(
        preferred_departure_window_start=time(8, 0),
        preferred_departure_window_end=time(9, 0),
        preferred_seat_types=[SeatType.SECOND_CLASS],
    )
    scored = {
        item.evaluation.option.segments[0].legs[0].service_snapshot.train_number: item
        for item in score_feasible_options(plan, evaluations, preferences=preferences)
    }
    morning_dims = {
        item.dimension: item for item in scored["G6001"].breakdowns[0].dimensions
    }
    noon_dims = {
        item.dimension: item for item in scored["G6002"].breakdowns[0].dimensions
    }
    assert morning_dims[ScoreDimension.TIME_MATCH].utility == 1.0
    assert noon_dims[ScoreDimension.TIME_MATCH].utility == 0.0
    assert morning_dims[ScoreDimension.TRAIN_SEAT_MATCH].utility == 1.0
    assert noon_dims[ScoreDimension.TRAIN_SEAT_MATCH].utility == 0.0
    assert any(
        "G6001" in evidence and "SECOND_CLASS" in evidence
        for evidence in morning_dims[ScoreDimension.TRAIN_SEAT_MATCH].evidence
    )
    preferred_result = recommend_trip_plan(plan, evaluations, preferences=preferences)
    # 偏好条件下 G6001 在所有维度均不差于 G6002，因此 G6002 被支配而不推荐。
    assert [
        row.evaluation.option.segments[0].legs[0].service_snapshot.train_number
        for row in preferred_result.recommended
    ] == ["G6001"]
    assert preferred_result.recommended[0].profile_score > 0
    assert any(
        condition.kind.value == "SOFT_TIME_WINDOW"
        and condition.matched is True
        for condition in preferred_result.recommended[0].conditions
    )
    noon_alone = recommend_trip_plan(
        plan, [_eval_leg(plan, noon)], preferences=preferences
    )
    noon_conditions = {
        condition.kind.value: condition
        for condition in noon_alone.recommended[0].conditions
    }
    assert noon_conditions["SOFT_TIME_WINDOW"].matched is False
    assert noon_conditions["SOFT_TRAIN_SEAT"].matched is False


def test_hard_time_conditions_are_matched_and_reported_in_conditions() -> None:
    plan = _single_plan(departure_after=sh_dt(25, 7, 0), arrival_before=sh_dt(25, 12, 0))
    leg = make_leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G5001", price_fen=10000
    )
    evaluation = _eval_leg(plan, leg)
    assert evaluation.verdict.value == "FEASIBLE"
    result = recommend_trip_plan(plan, [evaluation])
    row = result.recommended[0]
    dims = {item.dimension: item for item in row.score_breakdowns[0].dimensions}
    assert dims[ScoreDimension.TIME_MATCH].utility == 1.0
    kinds = [condition.kind.value for condition in row.conditions]
    assert "TIME_WINDOW" in kinds
    assert all(condition.matched for condition in row.conditions)


def test_input_models_reject_unknown_fields_and_invalid_preference_window() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RecommendationPreferences(unknown_field=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        RecommendationPreferences(
            preferred_departure_window_start=time(9, 0),
            preferred_departure_window_end=time(8, 0),
        )
    with pytest.raises(ValidationError):
        RecommendationPreferences(preferred_departure_window_start=time(8, 0))
