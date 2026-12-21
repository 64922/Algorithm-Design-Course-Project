from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.planning import recommendation_experiment  # noqa: E402
from experiments.planning.experiment import run_experiment  # noqa: E402
from experiments.planning.recommendation_experiment import (  # noqa: E402
    build_recommendation_scenarios,
)


def _case(section: dict, name: str) -> dict:
    return next(item for item in section["fixed_cases"] if item["scenario"] == name)


def test_recommendation_experiment_reports_p0_p2_same_scoring_agreement() -> None:
    result = run_experiment(measure_timing=False)
    section = result["recommendation_experiment"]
    assert section["config"]["network_calls"] == 0
    assert section["config"]["model_generation_calls"] == 0
    assert section["config"]["scoring"]["profiles"] == [
        "COMPREHENSIVE",
        "ECONOMY",
        "TIME",
        "COMFORT",
    ]
    agreement = section["agreement"]
    assert agreement["primary_agreement_rate"] == 1.0
    assert agreement["recommended_set_agreement_rate"] == 1.0
    assert agreement["status_agreement_rate"] == 1.0
    assert agreement["score_agreement_rate"] == 1.0
    assert agreement["mismatch_scenarios"] == []
    assert section["validation"] == {
        "p2_primary_matches_p0": True,
        "p2_recommended_set_matches_p0": True,
        "p2_status_matches_p0": True,
        "p2_scores_match_p0": True,
    }
    assert section["scenario_cases"]
    assert all(
        case["primary_matches_p0"]
        and case["recommended_matches_p0"]
        and case["status_matches_p0"]
        and case["scores_match_p0"]
        for case in section["scenario_cases"]
    )


def test_recommendation_fixed_samples_cover_acceptance_numbers_and_boundaries() -> None:
    result = run_experiment(measure_timing=False)
    section = result["recommendation_experiment"]
    names = {item["scenario"] for item in section["fixed_cases"]}
    assert names == {scenario.name for scenario in build_recommendation_scenarios()}
    assert {
        "budget_900_diff_224",
        "time_window_diff_38",
        "dual_relaxation_priority",
        "single_option_tag_merge",
        "constant_metrics_ties",
        "unknown_price_waiting_verification",
        "pareto_tradeoff",
    } <= names

    budget_case = _case(section, "budget_900_diff_224")
    p2 = budget_case["p2"]
    assert p2["status"] == "NO_SOLUTION"
    assert p2["relaxation"]["minimum_budget_increment_fen"] == 22400
    assert p2["relaxation"]["minimum_time_adjustment_minutes"] is None
    assert "224" in p2["relaxation"]["budget_increment_display"]
    assert p2["relaxation"]["suggestions"][0]["changed_condition_count"] == 1

    time_case = _case(section, "time_window_diff_38")
    p2_time = time_case["p2"]
    assert p2_time["status"] == "NO_SOLUTION"
    assert p2_time["relaxation"]["minimum_time_adjustment_minutes"] == 38
    assert p2_time["relaxation"]["time_adjustment_display"] == "38 分钟"

    dual = _case(section, "dual_relaxation_priority")
    p2_dual = dual["p2"]
    assert p2_dual["status"] == "NO_SOLUTION"
    relaxation = p2_dual["relaxation"]
    assert relaxation["minimum_budget_increment_fen"] == 22400
    assert relaxation["minimum_time_adjustment_minutes"] == 38
    suggestion = relaxation["suggestions"][0]
    assert suggestion["changed_condition_count"] == 2
    assert {change["kind"] for change in suggestion["changes"]} == {
        "INCREASE_BUDGET",
        "EXTEND_ARRIVAL_BEFORE",
    }
    assert len(suggestion["unit_summaries"]) == 2

    single = _case(section, "single_option_tag_merge")
    p2_single = single["p2"]
    assert len(p2_single["recommended_option_ids"]) == 1
    assert p2_single["recommended_tags"][0] == [
        "COMPREHENSIVE",
        "CHEAPEST",
        "FASTEST",
    ]

    constant = _case(section, "constant_metrics_ties")
    p2_constant = constant["p2"]
    assert p2_constant["status"] == "RECOMMENDED"
    assert p2_constant["comprehensive_scores"][0] == 100.0
    assert len(p2_constant["recommended_option_ids"]) <= 3

    unknown = _case(section, "unknown_price_waiting_verification")
    p2_unknown = unknown["p2"]
    assert p2_unknown["status"] == "INSUFFICIENT_INFORMATION"
    assert p2_unknown["recommended_option_ids"] == []
    assert p2_unknown["relaxation"] is None

    # 固定实验输出结构可复现。
    second = run_experiment(measure_timing=False)
    assert json.dumps(
        result["recommendation_experiment"],
        ensure_ascii=False,
        sort_keys=True,
    ) == json.dumps(
        second["recommendation_experiment"],
        ensure_ascii=False,
        sort_keys=True,
    )


def test_recommendation_experiment_without_cases_does_not_report_fake_full_agreement(
    monkeypatch,
) -> None:
    monkeypatch.setattr(recommendation_experiment, "build_scenarios", lambda: [])
    monkeypatch.setattr(
        recommendation_experiment, "build_recommendation_scenarios", lambda: []
    )
    result = recommendation_experiment.run_recommendation_experiment()
    agreement = result["agreement"]
    assert agreement["case_count"] == 0
    assert agreement["scenario_count"] == 0
    assert agreement["fixed_count"] == 0
    assert agreement["primary_agreement_rate"] is None
    assert agreement["recommended_set_agreement_rate"] is None
    assert agreement["status_agreement_rate"] is None
    assert agreement["score_agreement_rate"] is None
    assert agreement["mismatch_scenarios"] == []
    assert result["validation"] == {
        "p2_primary_matches_p0": False,
        "p2_recommended_set_matches_p0": False,
        "p2_status_matches_p0": False,
        "p2_scores_match_p0": False,
    }
