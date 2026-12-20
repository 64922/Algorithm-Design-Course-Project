from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from experiments.planning.experiment import run_experiment  # noqa: E402
from experiments.planning.scenarios import build_scenarios  # noqa: E402


def _scenario(result: dict, name: str) -> dict:
    return next(item for item in result["scenarios"] if item["scenario"] == name)


def test_fixed_scenarios_cover_boundaries_and_p2_matches_p0() -> None:
    result = run_experiment(measure_timing=False)
    validation = result["summary"]["validation"]
    assert validation == {
        "p2_feasible_set_matches_p0": True,
        "p2_best_matches_p0": True,
        "p2_hard_violations_zero": True,
        "greedy_failure_counterexample_present": True,
    }
    assert result["summary"]["p2_feasible_mismatches"] == []
    assert result["summary"]["p2_best_mismatches"] == []
    assert result["summary"]["by_algorithm"]["P2"]["optimal_agreement_rate"] == 1.0
    assert result["summary"]["by_algorithm"]["P2"]["feasible_set_agreement_rate"] == 1.0
    assert result["summary"]["by_algorithm"]["P2"]["hard_violation_count"] == 0
    assert result["summary"]["by_algorithm"]["P0"]["hard_violation_count"] == 0

    names = {item["scenario"] for item in result["scenarios"]}
    assert names == {scenario.name for scenario in build_scenarios()}
    boundaries = {
        boundary
        for item in result["scenarios"]
        for boundary in item["boundaries"]
    }
    for required in (
        "29分钟",
        "30分钟",
        "180分钟",
        "181分钟",
        "同城异站",
        "跨午夜衔接",
        "三人两票",
        "未知价格",
        "预算恰好用尽",
        "局部超支",
        "锁定段",
        "局部修改超预算",
        "常量指标",
        "极值重合",
        "多个目标选中同一方案",
        "贪心失败反例",
    ):
        assert required in boundaries

    for item in result["scenarios"]:
        p0 = item["algorithms"]["P0"]
        p1 = item["algorithms"]["P1"]
        p2 = item["algorithms"]["P2"]
        assert p2["feasible_option_ids"] == p0["feasible_option_ids"]
        assert p2["best_option_id"] == p0["best_option_id"]
        assert p2["visited_nodes"] <= p0["visited_nodes"]
        assert p2["hard_violation_count"] == 0
        assert p0["hard_violation_count"] == 0
        assert p2["node_reduction_ratio"] == p0["node_reduction_ratio"] or (
            p0["visited_nodes"] > 0
            and p2["node_reduction_ratio"]
            == round(
                (p0["visited_nodes"] - p2["visited_nodes"]) / p0["visited_nodes"], 6
            )
        )
        if p1["feasible_option_ids"]:
            assert p1["feasible_count"] == 1

    transfer = _scenario(result, "transfer_boundary_29_30_180_181")
    assert transfer["algorithms"]["P0"]["feasible_count"] == 4
    assert transfer["algorithms"]["P2"]["feasible_count"] == 4
    assert transfer["algorithms"]["P0"]["visited_nodes"] == 16
    assert transfer["algorithms"]["P2"]["visited_nodes"] == 7
    assert transfer["algorithms"]["P2"]["pruned_branches"] == 3

    three = _scenario(result, "three_passengers_two_tickets")
    assert three["algorithms"]["P0"]["feasible_count"] == 1
    assert three["algorithms"]["P0"]["conflict_count"] == 1
    assert three["algorithms"]["P2"]["visited_nodes"] < three["algorithms"]["P0"]["visited_nodes"]

    unknown = _scenario(result, "unknown_price_and_availability")
    assert unknown["algorithms"]["P0"]["feasible_count"] == 0
    assert unknown["algorithms"]["P2"]["feasible_count"] == 0
    assert unknown["algorithms"]["P2"]["unverified_count"] == 1
    assert unknown["algorithms"]["P2"]["visited_nodes"] == 3

    exact = _scenario(result, "budget_exactly_exhausted")
    assert exact["algorithms"]["P2"]["best_total_price_fen"] == 15000
    assert exact["algorithms"]["P2"]["visited_nodes"] == 4
    assert exact["algorithms"]["P0"]["visited_nodes"] == 7

    local = _scenario(result, "segment_budget_local_overrun")
    assert local["algorithms"]["P2"]["best_total_price_fen"] == 17000
    assert local["algorithms"]["P2"]["visited_nodes"] == 4
    assert local["algorithms"]["P2"]["conflict_count"] == 1

    locked = _scenario(result, "locked_segment_keeps_original")
    assert locked["locked_positions"] == [1]
    assert locked["algorithms"]["P0"]["best_trains"] == ["G1001", "G2001"]
    assert locked["algorithms"]["P2"]["best_trains"] == ["G1001", "G2001"]

    over_budget = _scenario(result, "locked_return_change_over_budget")
    assert over_budget["algorithms"]["P0"]["feasible_count"] == 0
    assert over_budget["algorithms"]["P0"]["conflict_count"] == 1
    assert over_budget["algorithms"]["P2"]["feasible_count"] == 0
    assert over_budget["algorithms"]["P2"]["conflict_count"] == 0
    assert over_budget["algorithms"]["P2"]["pruned_branches"] == 1

    constant = _scenario(result, "constant_metrics_ties")
    assert constant["algorithms"]["P0"]["feasible_count"] == 4
    assert constant["algorithms"]["P2"]["feasible_count"] == 4
    assert constant["algorithms"]["P2"]["solution_diversity"] == 4
    assert constant["algorithms"]["P2"]["optimal_tie_count"] == 4
    assert constant["algorithms"]["P2"]["best_option_id"] == constant["algorithms"]["P0"][
        "best_option_id"
    ]

    same = _scenario(result, "same_option_price_and_time")
    assert same["algorithms"]["P2"]["best_trains"] == ["G9201"]

    greedy = _scenario(result, "greedy_failure_counterexample")
    assert greedy["algorithms"]["P0"]["feasible_count"] == 1
    assert greedy["algorithms"]["P2"]["feasible_count"] == 1
    assert greedy["algorithms"]["P1"]["feasible_count"] == 0
    assert greedy["algorithms"]["P1"]["best_matches_p0"] is False
    assert "greedy_failure_counterexample" in result["summary"]["greedy_failure_scenarios"]

    preferred = _scenario(result, "preferred_budget_never_prunes")
    assert preferred["algorithms"]["P2"]["feasible_count"] == 4
    assert preferred["algorithms"]["P2"]["pruned_branches"] == 0
    assert (
        preferred["algorithms"]["P2"]["visited_nodes"]
        == preferred["algorithms"]["P0"]["visited_nodes"]
    )

    p0_total = result["summary"]["by_algorithm"]["P0"]["total_visited_nodes"]
    p2_total = result["summary"]["by_algorithm"]["P2"]["total_visited_nodes"]
    assert p2_total < p0_total
    assert result["summary"]["by_algorithm"]["P2"]["weighted_node_reduction_ratio"] == round(
        (p0_total - p2_total) / p0_total, 6
    )


def test_experiment_structural_output_is_reproducible_and_offline() -> None:
    first = run_experiment(measure_timing=False)
    second = run_experiment(measure_timing=False)
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    )
    for item in first["scenarios"]:
        for algorithm in item["algorithms"].values():
            assert algorithm["elapsed_ms"] is None
    assert first["summary"]["by_algorithm"]["P2"]["mean_elapsed_ms"] is None

    timed = run_experiment(measure_timing=True, timing_repeats=2)
    for item in timed["scenarios"]:
        for algorithm in item["algorithms"].values():
            assert algorithm["elapsed_ms"] is not None
            assert algorithm["elapsed_ms"] >= 0
    assert timed["summary"]["by_algorithm"]["P2"]["mean_elapsed_ms"] is not None
    for left, right in zip(first["scenarios"], timed["scenarios"], strict=True):
        for mode in ("P0", "P1", "P2"):
            left_algorithm = dict(left["algorithms"][mode])
            right_algorithm = dict(right["algorithms"][mode])
            left_algorithm.pop("elapsed_ms")
            right_algorithm.pop("elapsed_ms")
            assert left_algorithm == right_algorithm

    completed = subprocess.run(
        [sys.executable, str(ROOT / "experiments" / "planning" / "cli.py"), "--no-timing"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload == first
    serialized = completed.stdout.lower()
    for forbidden in ("api_key", "deepseek_api_key", ".env", "traceback", "c:\\"):
        assert forbidden not in serialized
