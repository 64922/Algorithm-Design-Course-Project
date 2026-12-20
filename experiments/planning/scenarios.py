"""P0/P1/P2 对照实验的 12 个固定边界场景（Issue #16）。"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.railway.enums import AvailabilityStatus  # noqa: E402
from app.trips.enums import BudgetMode, BudgetScope  # noqa: E402

from experiments.planning.fixtures import (  # noqa: E402
    PlanningScenario,
    budget,
    city_location,
    leg,
    plan,
    segment,
    sh_dt,
    two_segment_plan,
)


def _transfer_boundary_scenario() -> PlanningScenario:
    first = leg("HKN", "NKH", sh_dt(25, 8), sh_dt(25, 10), train_number="G3101", price_fen=6000)
    waits = ((29, "G3201"), (30, "G3202"), (180, "G3203"), (181, "G3204"))
    first_segment_options: list[list] = []
    for minutes, number in waits:
        departure = sh_dt(25, 10) + timedelta(minutes=minutes)
        outbound = leg(
            "NKH",
            "AOH",
            departure,
            departure + timedelta(minutes=120),
            position=2,
            train_number=number,
            price_fen=4000,
        )
        first_segment_options.append([first, outbound])
    mismatch_outbound = leg(
        "NJH",
        "AOH",
        sh_dt(25, 11),
        sh_dt(25, 13),
        position=2,
        train_number="G3205",
        price_fen=4000,
    )
    first_segment_options.append([first, mismatch_outbound])
    second_options = [
        [leg("AOH", "HKN", sh_dt(25, 18), sh_dt(25, 22), train_number="G3301", price_fen=5000)],
        [leg("AOH", "HKN", sh_dt(25, 19), sh_dt(25, 23), train_number="G3302", price_fen=6000)],
    ]
    return PlanningScenario(
        name="transfer_boundary_29_30_180_181",
        title="换乘窗口 29/30/180/181 分钟与同城异站",
        boundaries=("29分钟", "30分钟", "180分钟", "181分钟", "同城异站"),
        plan=two_segment_plan("transfer_boundary_29_30_180_181"),
        options_by_segment={1: first_segment_options, 2: second_options},
        notes="30/180 端点可行；29/181 与同城异站被约束排除；P2 在前缀剪枝。",
    )


def _overnight_scenario() -> PlanningScenario:
    early = leg("HKN", "AOH", sh_dt(25, 12), sh_dt(25, 18), train_number="G1001", price_fen=15000)
    late = leg("HKN", "AOH", sh_dt(25, 21), sh_dt(26, 0, 20), train_number="G1002", price_fen=12000)
    too_early = leg(
        "AOH", "HKN", sh_dt(26, 0, 40), sh_dt(26, 4, 40), train_number="G2001", price_fen=8000
    )
    exact = leg(
        "AOH", "HKN", sh_dt(26, 0, 50), sh_dt(26, 4, 50), train_number="G2002", price_fen=9000
    )
    later = leg("AOH", "HKN", sh_dt(26, 6), sh_dt(26, 10), train_number="G2003", price_fen=7000)
    return PlanningScenario(
        name="overnight_connection",
        title="跨午夜衔接与最短停留 30 分钟边界",
        boundaries=("跨午夜衔接", "最短停留恰好满足"),
        plan=two_segment_plan(
            "overnight_connection", min_stay=30, second_date=date(2026, 12, 26)
        ),
        options_by_segment={1: [[early], [late]], 2: [[too_early], [exact], [later]]},
        notes="后段 00:20 跨日到达，次日 00:50 衔接恰好满足 30 分钟最短停留。",
    )


def _three_passengers_scenario() -> PlanningScenario:
    insufficient = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G3001", remaining=2
    )
    sufficient = leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train_number="G3002")
    second = leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G4001")
    return PlanningScenario(
        name="three_passengers_two_tickets",
        title="三人同行仅剩两张余票",
        boundaries=("三人两票", "余票硬约束"),
        plan=two_segment_plan("three_passengers_two_tickets", passenger_count=3),
        options_by_segment={1: [[insufficient], [sufficient]], 2: [[second]]},
        notes="余票 2 小于 3 人，P0 记录冲突，P2 在前缀剪枝。",
    )


def _unknown_price_scenario() -> PlanningScenario:
    known = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=12000)
    unknown = leg(
        "HKN",
        "AOH",
        sh_dt(25, 9),
        sh_dt(25, 13),
        train_number="G1002",
        price_fen=None,
        remaining=None,
        availability=AvailabilityStatus.UNKNOWN,
    )
    second = leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2001", price_fen=5000)
    return PlanningScenario(
        name="unknown_price_and_availability",
        title="票价与余票未知不被预算下界排除",
        boundaries=("未知价格", "未知余票", "预算下界不排除未知"),
        plan=two_segment_plan(
            "unknown_price_and_availability",
            hard_budget=budget(10000, BudgetScope.TRIP_TOTAL),
        ),
        options_by_segment={1: [[known], [unknown]], 2: [[second]]},
        notes="已知价分支因预算下界剪枝；未知价分支保留为待核实，不冒充可行。",
    )


def _budget_exact_scenario() -> PlanningScenario:
    first_a = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=8000)
    first_b = leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train_number="G1002", price_fen=9000)
    second_a = leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2001", price_fen=7000)
    second_b = leg("AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train_number="G2002", price_fen=8000)
    return PlanningScenario(
        name="budget_exactly_exhausted",
        title="硬预算恰好用尽与严格超限剪枝",
        boundaries=("预算恰好用尽", "严格超限才剪枝", "预算下界后缀和"),
        plan=two_segment_plan(
            "budget_exactly_exhausted",
            hard_budget=budget(15000, BudgetScope.TRIP_TOTAL),
        ),
        options_by_segment={1: [[first_a], [first_b]], 2: [[second_a], [second_b]]},
        notes="8000+7000 恰好等于上限保留；9000+最低余段 7000 严格超限在前缀剪枝。",
    )


def _segment_budget_scenario() -> PlanningScenario:
    first_over = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=12000
    )
    first_ok = leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train_number="G1002", price_fen=8000)
    second_ok = leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2001", price_fen=9000
    )
    second_over = leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train_number="G2002", price_fen=15000
    )
    return PlanningScenario(
        name="segment_budget_local_overrun",
        title="段作用域预算局部超支",
        boundaries=("局部超支", "段作用域预算", "叶节点冲突保留"),
        plan=two_segment_plan(
            "segment_budget_local_overrun",
            hard_budget=budget(10000, BudgetScope.SEGMENT_TOTAL),
        ),
        options_by_segment={1: [[first_over], [first_ok]], 2: [[second_ok], [second_over]]},
        notes="第 1 段单段预算超限在前缀剪枝；第 2 段超限在叶节点记录冲突。",
    )


def _locked_segment_scenario() -> PlanningScenario:
    locked = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=10000)
    cheaper_alt = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1000", price_fen=2000
    )
    second_cheap = leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2001", price_fen=5000
    )
    second_expensive = leg(
        "AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train_number="G2002", price_fen=9000
    )
    return PlanningScenario(
        name="locked_segment_keeps_original",
        title="锁定段仅保留原项（局部修改返程）",
        boundaries=("锁定段", "局部修改", "局部修改超预算冲突"),
        plan=two_segment_plan(
            "locked_segment_keeps_original",
            hard_budget=budget(16000, BudgetScope.TRIP_TOTAL),
            locked_first=locked,
        ),
        options_by_segment={1: [[cheaper_alt]], 2: [[second_cheap], [second_expensive]]},
        notes="PlanSegment.legs 非空表示锁定；候选树中的更便宜替代项不会被采用。",
    )


def _locked_over_budget_scenario() -> PlanningScenario:
    locked = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=10000)
    changed_return = leg(
        "AOH", "HKN", sh_dt(25, 16), sh_dt(25, 20), train_number="G2001", price_fen=6000
    )
    return PlanningScenario(
        name="locked_return_change_over_budget",
        title="锁定去程后局部修改返程导致总预算超支",
        boundaries=("局部修改超预算", "锁定段", "无可行组合"),
        plan=two_segment_plan(
            "locked_return_change_over_budget",
            hard_budget=budget(15000, BudgetScope.TRIP_TOTAL),
            locked_first=locked,
        ),
        options_by_segment={1: [], 2: [[changed_return]]},
        notes=(
            "锁定去程 10000 + 修改后返程 6000 超过 15000；"
            "P0 记录叶节点冲突，P2 由预算下界前缀剪枝，均无可行解。"
        ),
    )


def _constant_metrics_scenario() -> PlanningScenario:
    first_options = [
        [leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G9001", price_fen=10000)],
        [leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 11), train_number="G9002", price_fen=10000)],
    ]
    second_options = [
        [leg("AOH", "HKN", sh_dt(25, 12), sh_dt(25, 14), train_number="G9101", price_fen=10000)],
        [leg("AOH", "HKN", sh_dt(25, 13), sh_dt(25, 15), train_number="G9102", price_fen=10000)],
    ]
    return PlanningScenario(
        name="constant_metrics_ties",
        title="常量指标与极值重合：无除零且确定性并列决胜",
        boundaries=("常量指标", "极值重合", "无除零", "并列确定性"),
        plan=two_segment_plan("constant_metrics_ties"),
        options_by_segment={1: first_options, 2: second_options},
        notes="全部方案票价与总耗时相同，稳定标识作决胜，结果可复现。",
    )


def _same_option_scenario() -> PlanningScenario:
    best = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 10), train_number="G9201", price_fen=10000)
    slower_more_expensive = leg(
        "HKN", "AOH", sh_dt(25, 9), sh_dt(25, 12), train_number="G9202", price_fen=12000
    )
    middle = leg("HKN", "AOH", sh_dt(25, 10), sh_dt(25, 12), train_number="G9203", price_fen=11000)
    return PlanningScenario(
        name="same_option_price_and_time",
        title="多个目标选中同一方案（最低价且最短耗时）",
        boundaries=("多个目标选中同一方案", "极值重合"),
        plan=plan(
            "same_option_price_and_time",
            [segment(1, city_location("武汉"), city_location("上海"), date(2026, 12, 25))],
        ),
        options_by_segment={1: [[best], [slower_more_expensive], [middle]]},
        notes="同一方案同时为最低价与最短耗时，P0/P1/P2 选择一致。",
    )


def _greedy_failure_scenario() -> PlanningScenario:
    cheap_late = leg(
        "HKN", "AOH", sh_dt(25, 8), sh_dt(25, 20), train_number="G1101", price_fen=10000
    )
    fast_early = leg(
        "HKN", "AOH", sh_dt(25, 7), sh_dt(25, 9), train_number="G1102", price_fen=15000
    )
    second_cheap = leg(
        "AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2101", price_fen=10000
    )
    second_late = leg(
        "AOH", "HKN", sh_dt(25, 21), sh_dt(25, 23), train_number="G2102", price_fen=40000
    )
    return PlanningScenario(
        name="greedy_failure_counterexample",
        title="贪心失败反例：局部更便宜选择导致全程超预算",
        boundaries=("贪心失败反例", "P1 失败不代表无解", "P2 与 P0 最优一致"),
        plan=two_segment_plan(
            "greedy_failure_counterexample",
            hard_budget=budget(35000, BudgetScope.TRIP_TOTAL),
        ),
        options_by_segment={1: [[cheap_late], [fast_early]], 2: [[second_cheap], [second_late]]},
        notes="贪心先选 G1101 后只剩 G2102 可达但总价 50000 超预算；P0/P2 选 G1102+G2101=25000。",
    )


def _preferred_budget_scenario() -> PlanningScenario:
    first_a = leg("HKN", "AOH", sh_dt(25, 8), sh_dt(25, 12), train_number="G1001", price_fen=9000)
    first_b = leg("HKN", "AOH", sh_dt(25, 9), sh_dt(25, 13), train_number="G1002", price_fen=9500)
    second_a = leg("AOH", "HKN", sh_dt(25, 14), sh_dt(25, 18), train_number="G2001", price_fen=5000)
    second_b = leg("AOH", "HKN", sh_dt(25, 15), sh_dt(25, 19), train_number="G2002", price_fen=8500)
    return PlanningScenario(
        name="preferred_budget_never_prunes",
        title="偏好预算仅提示，不参与剪枝",
        boundaries=("软偏好不排除", "偏好预算"),
        plan=two_segment_plan(
            "preferred_budget_never_prunes",
            preferred_budget=budget(100, BudgetScope.TRIP_TOTAL, mode=BudgetMode.PREFERRED),
        ),
        options_by_segment={1: [[first_a], [first_b]], 2: [[second_a], [second_b]]},
        notes="偏好预算远低于所有方案仍保留全部 4 个可行组合，P2 不剪枝。",
    )


def build_scenarios() -> list[PlanningScenario]:
    return [
        _transfer_boundary_scenario(),
        _overnight_scenario(),
        _three_passengers_scenario(),
        _unknown_price_scenario(),
        _budget_exact_scenario(),
        _segment_budget_scenario(),
        _locked_segment_scenario(),
        _locked_over_budget_scenario(),
        _constant_metrics_scenario(),
        _same_option_scenario(),
        _greedy_failure_scenario(),
        _preferred_budget_scenario(),
    ]


__all__ = ["build_scenarios"]
