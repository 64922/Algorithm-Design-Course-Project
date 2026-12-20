"""P0/P1/P2 规划组合搜索固定实验与对照指标（Issue #16）。

仅测量 `search_options` 调用耗时，不包含候选树构造、网络或模型生成时间。
结构字段可复现；耗时字段随机器负载变化，不属于可复现结构。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.planning.constraints import evaluate_option  # noqa: E402
from app.planning.enums import OptionVerdict  # noqa: E402
from app.planning.search import (  # noqa: E402
    SearchMode,
    SearchOutcome,
    default_rank_key,
    search_options,
    select_best,
)
from app.planning.transfer import StationTransferPolicy  # noqa: E402
from app.trips.schemas import TripPlan  # noqa: E402

from experiments.planning.fixtures import PlanningScenario  # noqa: E402
from experiments.planning.recommendation_experiment import (  # noqa: E402
    run_recommendation_experiment,
)
from experiments.planning.scenarios import build_scenarios  # noqa: E402

SCHEMA_VERSION = "railmind-planning-search-p0-p2-v1"
DEFAULT_TIMING_REPEATS = 50


def _run_with_timing(
    scenario: PlanningScenario,
    mode: SearchMode,
    policy: StationTransferPolicy,
    *,
    measure_timing: bool,
    timing_repeats: int,
) -> tuple[SearchOutcome, float | None]:
    if not measure_timing:
        outcome = search_options(
            scenario.plan,
            scenario.options_by_segment,
            policy=policy,
            mode=mode,
        )
        return outcome, None
    started = time.perf_counter()
    outcome = search_options(
        scenario.plan,
        scenario.options_by_segment,
        policy=policy,
        mode=mode,
    )
    total_seconds = time.perf_counter() - started
    for _ in range(max(1, timing_repeats) - 1):
        started = time.perf_counter()
        search_options(
            scenario.plan,
            scenario.options_by_segment,
            policy=policy,
            mode=mode,
        )
        total_seconds += time.perf_counter() - started
    elapsed_ms = round(total_seconds / max(1, timing_repeats) * 1000.0, 4)
    return outcome, elapsed_ms


def _trains(evaluation: Any) -> list[str]:
    return [
        leg.service_snapshot.train_number
        for segment in evaluation.option.segments
        for leg in segment.legs
    ]


def _hard_violation_count(
    plan: TripPlan,
    evaluation: Any,
    policy: StationTransferPolicy,
) -> int:
    if evaluation.conflicts:
        return 1
    recheck = evaluate_option(plan, evaluation.option.segments, policy=policy)
    if recheck.conflicts or recheck.verdict is OptionVerdict.CONFLICT:
        return 1
    return 0


def _algorithm_result(
    scenario: PlanningScenario,
    outcome: SearchOutcome,
    elapsed_ms: float | None,
    *,
    policy: StationTransferPolicy,
    p0_feasible_ids: set[str],
    p0_best_id: str | None,
    p0_visited_nodes: int,
) -> dict[str, Any]:
    feasible = [
        evaluation
        for evaluation in outcome.evaluations
        if evaluation.verdict is OptionVerdict.FEASIBLE
    ]
    feasible_ids = sorted({str(evaluation.option.option_id) for evaluation in feasible})
    best = select_best(outcome.evaluations)
    best_id = str(best.option.option_id) if best is not None else None
    best_rank_key = (
        list(default_rank_key(best)) if best is not None else None
    )
    top_tie_count = 0
    if best is not None:
        best_key = default_rank_key(best)
        top_tie_count = sum(
            1 for evaluation in feasible if default_rank_key(evaluation) == best_key
        )
    hard_violations = sum(
        _hard_violation_count(scenario.plan, evaluation, policy)
        for evaluation in feasible
    )
    node_reduction = (
        round((p0_visited_nodes - outcome.metrics.visited_nodes) / p0_visited_nodes, 6)
        if p0_visited_nodes
        else 0.0
    )
    return {
        "mode": outcome.mode.value,
        "visited_nodes": outcome.metrics.visited_nodes,
        "examined_candidates": outcome.metrics.examined_candidates,
        "pruned_branches": outcome.metrics.pruned_branches,
        "evaluated_leaves": outcome.metrics.evaluated_leaves,
        "feasible_count": len(feasible),
        "conflict_count": sum(
            1 for item in outcome.evaluations if item.verdict is OptionVerdict.CONFLICT
        ),
        "unverified_count": sum(
            1 for item in outcome.evaluations if item.verdict is OptionVerdict.UNVERIFIED
        ),
        "feasible_option_ids": feasible_ids,
        "best_option_id": best_id,
        "best_trains": _trains(best) if best is not None else [],
        "best_rank_key": best_rank_key,
        "best_total_price_fen": best.total_price_fen if best is not None else None,
        "best_total_travel_minutes": (
            best.total_travel_minutes if best is not None else None
        ),
        "hard_violation_count": hard_violations,
        "solution_diversity": len(feasible_ids),
        "optimal_tie_count": top_tie_count,
        "node_reduction_ratio": node_reduction,
        "feasible_set_equal_p0": feasible_ids == sorted(p0_feasible_ids),
        "best_matches_p0": best_id == p0_best_id,
        "locked_positions": list(outcome.locked_positions),
        "elapsed_ms": elapsed_ms,
    }


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 6) if values else 0.0


def _run_scenario(
    scenario: PlanningScenario,
    policy: StationTransferPolicy,
    *,
    measure_timing: bool,
    timing_repeats: int,
) -> dict[str, Any]:
    outcomes: dict[str, SearchOutcome] = {}
    elapsed_by_mode: dict[str, float | None] = {}
    for mode in (SearchMode.P0, SearchMode.P1, SearchMode.P2):
        outcome, elapsed_ms = _run_with_timing(
            scenario,
            mode,
            policy,
            measure_timing=measure_timing,
            timing_repeats=timing_repeats,
        )
        outcomes[mode.value] = outcome
        elapsed_by_mode[mode.value] = elapsed_ms

    p0_evaluations = outcomes["P0"].evaluations
    p0_feasible_ids = {
        str(evaluation.option.option_id)
        for evaluation in p0_evaluations
        if evaluation.verdict is OptionVerdict.FEASIBLE
    }
    p0_best = select_best(p0_evaluations)
    p0_best_id = str(p0_best.option.option_id) if p0_best is not None else None
    p0_visited = outcomes["P0"].metrics.visited_nodes
    algorithms = {
        mode.value: _algorithm_result(
            scenario,
            outcomes[mode.value],
            elapsed_by_mode[mode.value],
            policy=policy,
            p0_feasible_ids=p0_feasible_ids,
            p0_best_id=p0_best_id,
            p0_visited_nodes=p0_visited,
        )
        for mode in (SearchMode.P0, SearchMode.P1, SearchMode.P2)
    }
    return {
        "scenario": scenario.name,
        "title": scenario.title,
        "boundaries": list(scenario.boundaries),
        "notes": scenario.notes,
        "locked_positions": list(outcomes["P2"].locked_positions),
        "algorithms": algorithms,
    }


def _summarize(scenario_entries: list[dict[str, Any]]) -> dict[str, Any]:
    algorithm_names = ("P0", "P1", "P2")
    p0_entries = [entry["algorithms"]["P0"] for entry in scenario_entries]
    p0_total_visited = sum(entry["visited_nodes"] for entry in p0_entries)
    by_algorithm: dict[str, Any] = {}
    for name in algorithm_names:
        entries = [entry["algorithms"][name] for entry in scenario_entries]
        total_visited = sum(entry["visited_nodes"] for entry in entries)
        weighted_reduction = (
            round((p0_total_visited - total_visited) / p0_total_visited, 6)
            if p0_total_visited
            else 0.0
        )
        elapsed_values = [
            entry["elapsed_ms"]
            for entry in entries
            if entry["elapsed_ms"] is not None
        ]
        by_algorithm[name] = {
            "total_visited_nodes": total_visited,
            "weighted_node_reduction_ratio": weighted_reduction,
            "mean_scenario_node_reduction_ratio": _mean(
                [float(entry["node_reduction_ratio"]) for entry in entries]
            ),
            "feasible_set_agreement_rate": _mean(
                [1.0 if entry["feasible_set_equal_p0"] else 0.0 for entry in entries]
            ),
            "optimal_agreement_rate": _mean(
                [1.0 if entry["best_matches_p0"] else 0.0 for entry in entries]
            ),
            "hard_violation_count": sum(
                int(entry["hard_violation_count"]) for entry in entries
            ),
            "total_feasible_options": sum(
                int(entry["feasible_count"]) for entry in entries
            ),
            "mean_solution_diversity": _mean(
                [float(entry["solution_diversity"]) for entry in entries]
            ),
            "mean_optimal_tie_count": _mean(
                [float(entry["optimal_tie_count"]) for entry in entries]
            ),
            "mean_elapsed_ms": (
                round(sum(elapsed_values) / len(elapsed_values), 4)
                if elapsed_values and len(elapsed_values) == len(entries)
                else None
            ),
        }
    greedy_failure_scenarios = [
        entry["scenario"]
        for entry in scenario_entries
        if entry["algorithms"]["P1"]["feasible_count"] == 0
        and entry["algorithms"]["P0"]["feasible_count"] > 0
    ]
    p2_feasible_mismatches = [
        entry["scenario"]
        for entry in scenario_entries
        if not entry["algorithms"]["P2"]["feasible_set_equal_p0"]
    ]
    p2_best_mismatches = [
        entry["scenario"]
        for entry in scenario_entries
        if not entry["algorithms"]["P2"]["best_matches_p0"]
    ]
    return {
        "scenario_count": len(scenario_entries),
        "by_algorithm": by_algorithm,
        "greedy_failure_scenarios": greedy_failure_scenarios,
        "p2_feasible_mismatches": p2_feasible_mismatches,
        "p2_best_mismatches": p2_best_mismatches,
        "validation": {
            "p2_feasible_set_matches_p0": not p2_feasible_mismatches,
            "p2_best_matches_p0": not p2_best_mismatches,
            "p2_hard_violations_zero": by_algorithm["P2"]["hard_violation_count"] == 0,
            "greedy_failure_counterexample_present": (
                "greedy_failure_counterexample" in greedy_failure_scenarios
            ),
        },
    }


def run_experiment(
    *,
    measure_timing: bool = True,
    timing_repeats: int = DEFAULT_TIMING_REPEATS,
) -> dict[str, Any]:
    scenarios = build_scenarios()
    policy = StationTransferPolicy()
    scenario_entries = [
        _run_scenario(
            scenario,
            policy,
            measure_timing=measure_timing,
            timing_repeats=timing_repeats,
        )
        for scenario in scenarios
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "config": {
            "fixed_data": True,
            "network_calls": 0,
            "model_generation_calls": 0,
            "scoring": {
                "name": "minimal_price_then_travel_minutes_v1",
                "rank_key": "ascending (total_price_fen, total_travel_minutes)",
                "tie_break": "stable segment/leg signature, then option_id",
                "scope_note": (
                    "P0/P1/P2 搜索对照保留最小确定性排序；"
                    "统一五维评分、Pareto 推荐与放宽试算的 P0/P2 一致率见 "
                    "recommendation_experiment（#17）"
                ),
            },
            "node_definition": (
                "visited_nodes 为根节点加实际进入的候选前缀/叶节点；"
                "被剪枝候选计入 examined_candidates 与 pruned_branches，不计入 visited_nodes"
            ),
            "timing": {
                "measure_timing": measure_timing,
                "repeats": timing_repeats,
                "scope": "仅 search_options 调用；不含候选树构造、网络与模型生成时间",
            },
        },
        "scenarios": scenario_entries,
        "summary": _summarize(scenario_entries),
        "recommendation_experiment": run_recommendation_experiment(policy),
    }


__all__ = ["DEFAULT_TIMING_REPEATS", "SCHEMA_VERSION", "run_experiment"]
