from __future__ import annotations

from collections.abc import Mapping

from app.planning.schemas import OptionEvaluation
from app.planning.search import SearchMode, search_options
from app.planning.transfer import StationTransferPolicy
from app.trips.schemas import PlanLeg, TripPlan


def compose_option_evaluations(
    plan: TripPlan,
    options_by_segment: Mapping[int, list[list[PlanLeg]]],
    *,
    policy: StationTransferPolicy,
) -> list[OptionEvaluation]:
    """生产规划统一复用 P2 剪枝 DFS（不向用户暴露 P0/P1/P2 模式）。"""
    return search_options(
        plan,
        options_by_segment,
        policy=policy,
        mode=SearchMode.P2,
    ).evaluations


__all__ = ["compose_option_evaluations"]
