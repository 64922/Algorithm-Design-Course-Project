"""推荐与无解放宽的固定离线实验（Issue #17）。

复用正式评分、Pareto 推荐与放宽试算，复核 P0/P2 在统一评分口径下的一致率；
不访问网络、不调用模型生成、不消耗外部额度。
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.planning.enums import PreferenceProfile  # noqa: E402
from app.planning.recommendation import recommend_trip_plan  # noqa: E402
from app.planning.schemas import RecommendationResult  # noqa: E402
from app.planning.scoring import PROFILE_WEIGHTS  # noqa: E402
from app.planning.search import SearchMode, search_options  # noqa: E402
from app.planning.transfer import StationTransferPolicy  # noqa: E402
from app.railway.enums import AvailabilityStatus  # noqa: E402
from app.trips.enums import BudgetScope  # noqa: E402

from experiments.planning.fixtures import (  # noqa: E402
    PlanningScenario,
    budget,
    city_location,
    leg,
    plan,
    segment,
    sh_dt,
)
from experiments.planning.scenarios import build_scenarios  # noqa: E402

SCHEMA_VERSION = "railmind-planning-recommendation-v1"


def _with_time_bound(plan_segment, *, arrival_before=None):
    constraints = plan_segment.constraints.model_copy(
        update={"arrival_before": arrival_before}
    )
    return plan_segment.model_copy(update={"constraints": constraints})


def _budget_900_scenario() -> PlanningScenario:
    outbound = [
        leg(
            "HKN",
            "AOH",
            sh_dt(25, 8 + index),
            sh_dt(25, 12 + index),
            train_number=number,
            price_fen=price,
        )
        for index, (number, price) in enumerate(
            [("G3361", 33600), ("D2811", 28100), ("G3691", 36900)]
        )
    ]
    inbound = [
        leg(
            "AOH",
            "HKN",
            sh_dt(26, 8 + index),
            sh_dt(26, 12 + index),
            train_number=number,
            price_fen=price,
        )
        for index, (number, price) in enumerate(
            [("G3362", 33600), ("D2812", 28100), ("G3692", 36900)]
        )
    ]
    return PlanningScenario(
        name="budget_900_diff_224",
        title="预算 900 元固定样例：最低合计 1124 元，最小预算差 224 元",
        boundaries=("预算不足", "最小金额差 224 元", "双人往返"),
        plan=plan(
            "budget_900_diff_224",
            [
                segment(
                    1,
                    city_location("武汉"),
                    city_location("上海"),
                    date(2026, 12, 25),
                ),
                segment(
                    2,
                    city_location("上海"),
                    city_location("武汉"),
                    date(2026, 12, 26),
                ),
            ],
            passenger_count=2,
            hard_budget=budget(90000, BudgetScope.TRIP_TOTAL),
        ),
        options_by_segment={
            1: [[item] for item in outbound],
            2: [[item] for item in inbound],
        },
        notes=(
            "按原型固定票价 336/281/369 元换算为分；"
            "两人往返最低 112400 分，差 22400 分即 224 元。"
        ),
    )


def _time_38_scenario() -> PlanningScenario:
    base = segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))
    timed_segment = _with_time_bound(base, arrival_before=sh_dt(25, 6, 30))
    train_leg = leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 38),
        sh_dt(25, 7, 8),
        train_number="G3801",
        price_fen=10000,
    )
    return PlanningScenario(
        name="time_window_diff_38",
        title="时间窗固定样例：实际 07:08 到达晚于要求 06:30 共 38 分钟",
        boundaries=("时间窗冲突", "最小分钟差 38 分钟"),
        plan=plan("time_window_diff_38", [timed_segment], passenger_count=1),
        options_by_segment={1: [[train_leg]]},
        notes=(
            "原型最晚出发约束不在后端计划结构内，"
            "用既有 arrival_before 时间窗保留同一 38 分钟差值。"
        ),
    )


def _dual_relaxation_scenario() -> PlanningScenario:
    base = segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))
    timed_segment = _with_time_bound(base, arrival_before=sh_dt(25, 6, 30))
    train_leg = leg(
        "HKN",
        "AOH",
        sh_dt(25, 5, 38),
        sh_dt(25, 7, 8),
        train_number="G3901",
        price_fen=112400,
    )
    return PlanningScenario(
        name="dual_relaxation_priority",
        title="双项放宽：单项各不足，需同时放宽预算与到达时间窗",
        boundaries=("双项放宽", "优先改动项数少者", "单位不相加"),
        plan=plan(
            "dual_relaxation_priority",
            [timed_segment],
            passenger_count=1,
            hard_budget=budget(90000, BudgetScope.TRIP_TOTAL),
        ),
        options_by_segment={1: [[train_leg]]},
        notes="单项放宽后仍分别冲突，双项同时放宽才可行；金额与分钟分开展示。",
    )


def _single_option_scenario() -> PlanningScenario:
    train_leg = leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G7001",
        price_fen=12300,
    )
    return PlanningScenario(
        name="single_option_tag_merge",
        title="单一方案：综合、最低价、最短耗时标签与理由合并为一项",
        boundaries=("单一方案", "标签合并", "最多三项去重"),
        plan=plan(
            "single_option_tag_merge",
            [segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
            passenger_count=1,
        ),
        options_by_segment={1: [[train_leg]]},
        notes="唯一可行方案同时命中三类标签，仍只展示一套。",
    )


def _constant_metrics_scenario() -> PlanningScenario:
    first = leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G9001",
        price_fen=10000,
    )
    second = leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G9002",
        price_fen=10000,
    )
    return PlanningScenario(
        name="constant_metrics_ties",
        title="常量指标：价格与耗时相同，无除零且确定性并列",
        boundaries=("常量指标", "无除零", "并列稳定排序"),
        plan=plan(
            "constant_metrics_ties",
            [segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
            passenger_count=1,
        ),
        options_by_segment={1: [[second], [first]]},
        notes="所有可行方案价格/耗时相同，反向归一化常量赋同一分 1.0。",
    )


def _unknown_scenario() -> PlanningScenario:
    unknown = leg(
        "HKN",
        "AOH",
        sh_dt(25, 8),
        sh_dt(25, 10),
        train_number="G9101",
        price_fen=None,
        remaining=None,
        availability=AvailabilityStatus.UNKNOWN,
    )
    return PlanningScenario(
        name="unknown_price_waiting_verification",
        title="未知价格与余票：输出待核实，不判为不可行",
        boundaries=("未知价格", "未知余票", "待核实不误判"),
        plan=plan(
            "unknown_price_waiting_verification",
            [segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
            passenger_count=1,
        ),
        options_by_segment={1: [[unknown]]},
        notes="未知价格/余票不进入推荐，也不作为确定无解。",
    )


def _pareto_tradeoff_scenario() -> PlanningScenario:
    cheap_slow = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 11), train_number="G1001", price_fen=10000
    )
    middle = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G1002", price_fen=20000
    )
    fast_expensive = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 9), train_number="G1003", price_fen=30000
    )
    return PlanningScenario(
        name="pareto_tradeoff",
        title="Pareto 取舍：价格与耗时反向归一化及三套上限",
        boundaries=("Pareto 非支配集", "实际价差与耗时差", "四组权重"),
        plan=plan(
            "pareto_tradeoff",
            [segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
            passenger_count=1,
        ),
        options_by_segment={1: [[cheap_slow], [middle], [fast_expensive]]},
        notes="综合首选 G1001，最低价与 G1001 重合，最快为 G1003，补充 G1002 为备选。",
    )


def build_recommendation_scenarios() -> list[PlanningScenario]:
    return [
        _budget_900_scenario(),
        _time_38_scenario(),
        _dual_relaxation_scenario(),
        _single_option_scenario(),
        _constant_metrics_scenario(),
        _unknown_scenario(),
        _pareto_tradeoff_scenario(),
    ]


def _relaxation_payload(result: RecommendationResult) -> dict[str, Any] | None:
    relaxation = result.relaxation
    if relaxation is None:
        return None
    return {
        "data_sufficient": relaxation.data_sufficient,
        "minimum_budget_increment_fen": relaxation.minimum_budget_increment_fen,
        "minimum_time_adjustment_minutes": relaxation.minimum_time_adjustment_minutes,
        "budget_increment_display": relaxation.budget_increment_display,
        "time_adjustment_display": relaxation.time_adjustment_display,
        "suggestions": [
            {
                "changed_condition_count": suggestion.changed_condition_count,
                "changes": [
                    {
                        "kind": change.kind.value,
                        "unit": change.unit.value,
                        "delta": change.delta,
                        "field": change.field,
                    }
                    for change in suggestion.changes
                ],
                "unit_summaries": list(suggestion.unit_summaries),
                "resulting_feasible_option_ids": [
                    str(item) for item in suggestion.resulting_feasible_option_ids
                ],
                "message": suggestion.message,
            }
            for suggestion in relaxation.suggestions
        ],
        "notes": list(relaxation.notes),
    }


def _result_payload(result: RecommendationResult) -> dict[str, Any]:
    return {
        "status": result.status.value,
        "profile": result.profile.value,
        "feasible_count": result.feasible_count,
        "recommended_option_ids": [
            str(row.option_id) for row in result.recommended
        ],
        "primary_option_id": (
            str(result.recommended[0].option_id) if result.recommended else None
        ),
        "recommended_tags": [
            [tag.value for tag in row.tags] for row in result.recommended
        ],
        "comprehensive_scores": [
            row.comprehensive_score for row in result.recommended
        ],
        "profile_scores": [row.profile_score for row in result.recommended],
        "price_differences_fen": [
            row.price_difference_fen for row in result.recommended
        ],
        "duration_differences_minutes": [
            row.duration_difference_minutes for row in result.recommended
        ],
        "pareto_option_ids": [str(item) for item in result.pareto_option_ids],
        "profile_best": [
            {
                "profile": item.profile.value,
                "option_id": str(item.option_id),
                "total_score": item.total_score,
            }
            for item in result.profile_best
        ],
        "information_gaps": list(result.information_gaps),
        "relaxation": _relaxation_payload(result),
        "optimality_claim": result.optimality_claim,
    }


def _evaluate_case(
    scenario: PlanningScenario,
    policy: StationTransferPolicy,
) -> dict[str, Any]:
    results: dict[str, RecommendationResult] = {}
    for mode in (SearchMode.P0, SearchMode.P2):
        outcome = search_options(
            scenario.plan,
            scenario.options_by_segment,
            policy=policy,
            mode=mode,
        )
        results[mode.value] = recommend_trip_plan(
            scenario.plan,
            outcome.evaluations,
            options_by_segment=scenario.options_by_segment,
            policy=policy,
        )
    p0_payload = _result_payload(results["P0"])
    p2_payload = _result_payload(results["P2"])
    return {
        "scenario": scenario.name,
        "title": scenario.title,
        "boundaries": list(scenario.boundaries),
        "p0": p0_payload,
        "p2": p2_payload,
        "primary_matches_p0": p0_payload["primary_option_id"] == p2_payload["primary_option_id"],
        "recommended_matches_p0": (
            p0_payload["recommended_option_ids"] == p2_payload["recommended_option_ids"]
            and p0_payload["recommended_tags"] == p2_payload["recommended_tags"]
        ),
        "status_matches_p0": p0_payload["status"] == p2_payload["status"],
        "scores_match_p0": (
            p0_payload["comprehensive_scores"] == p2_payload["comprehensive_scores"]
            and p0_payload["profile_scores"] == p2_payload["profile_scores"]
            and p0_payload["pareto_option_ids"] == p2_payload["pareto_option_ids"]
            and p0_payload["profile_best"] == p2_payload["profile_best"]
        ),
    }


def _agreement_rate(cases: list[dict[str, Any]], key: str) -> float | None:
    if not cases:
        return None
    return round(sum(1 for item in cases if item[key]) / len(cases), 6)


def run_recommendation_experiment(
    policy: StationTransferPolicy | None = None,
) -> dict[str, Any]:
    resolved_policy = policy or StationTransferPolicy()
    scenario_cases = [
        _evaluate_case(scenario, resolved_policy)
        for scenario in build_scenarios()
    ]
    fixed_cases = [
        _evaluate_case(scenario, resolved_policy)
        for scenario in build_recommendation_scenarios()
    ]
    all_cases = scenario_cases + fixed_cases
    mismatch_scenarios = [
        item["scenario"]
        for item in all_cases
        if not (
            item["primary_matches_p0"]
            and item["recommended_matches_p0"]
            and item["status_matches_p0"]
            and item["scores_match_p0"]
        )
    ]
    has_cases = bool(all_cases)
    validation = {
        "p2_primary_matches_p0": has_cases
        and all(item["primary_matches_p0"] for item in all_cases),
        "p2_recommended_set_matches_p0": has_cases
        and all(item["recommended_matches_p0"] for item in all_cases),
        "p2_status_matches_p0": has_cases
        and all(item["status_matches_p0"] for item in all_cases),
        "p2_scores_match_p0": has_cases
        and all(item["scores_match_p0"] for item in all_cases),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "config": {
            "fixed_data": True,
            "network_calls": 0,
            "model_generation_calls": 0,
            "scoring": {
                "profiles": [profile.value for profile in PreferenceProfile],
                "weights": {
                    profile.value: {
                        dimension.value: weight
                        for dimension, weight in weights.items()
                    }
                    for profile, weights in PROFILE_WEIGHTS.items()
                },
                "price_duration_normalization": (
                    "(最大值 - 当前值) / (最大值 - 最小值)；常量同分不除零"
                ),
                "preference_policy": "未表达时间/车型/席别偏好不扣分；换乘便利 1/(1+换乘次数)",
            },
        },
        "scenario_cases": scenario_cases,
        "fixed_cases": fixed_cases,
        "agreement": {
            "case_count": len(all_cases),
            "scenario_count": len(scenario_cases),
            "fixed_count": len(fixed_cases),
            "primary_agreement_rate": _agreement_rate(
                all_cases, "primary_matches_p0"
            ),
            "recommended_set_agreement_rate": _agreement_rate(
                all_cases, "recommended_matches_p0"
            ),
            "status_agreement_rate": _agreement_rate(
                all_cases, "status_matches_p0"
            ),
            "score_agreement_rate": _agreement_rate(
                all_cases, "scores_match_p0"
            ),
            "mismatch_scenarios": mismatch_scenarios,
        },
        "validation": validation,
    }


__all__ = [
    "SCHEMA_VERSION",
    "build_recommendation_scenarios",
    "run_recommendation_experiment",
]
