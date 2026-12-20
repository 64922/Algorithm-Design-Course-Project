from __future__ import annotations

from app.planning.constraints import evaluate_option
from app.planning.schemas import OptionEvaluation, OptionSegment
from app.planning.transfer import StationTransferPolicy
from app.trips.schemas import PlanLeg, TripPlan


def compose_option_evaluations(
    plan: TripPlan,
    options_by_segment: dict[int, list[list[PlanLeg]]],
    *,
    policy: StationTransferPolicy,
) -> list[OptionEvaluation]:
    """按行程段顺序深度优先组合每段直达/一次换乘区间并逐一完整校验。"""
    positions = [
        segment.position for segment in sorted(plan.segments, key=lambda item: item.position)
    ]
    if any(not options_by_segment.get(position) for position in positions):
        return []
    evaluations: list[OptionEvaluation] = []

    def _visit(index: int, chosen: list[list[PlanLeg]]) -> None:
        if index == len(positions):
            option_segments = [
                OptionSegment(segment_position=position, legs=legs)
                for position, legs in zip(positions, chosen, strict=True)
            ]
            evaluations.append(evaluate_option(plan, option_segments, policy=policy))
            return
        position = positions[index]
        for legs in options_by_segment[position]:
            chosen.append(legs)
            _visit(index + 1, chosen)
            chosen.pop()

    _visit(0, [])
    return evaluations


__all__ = ["compose_option_evaluations"]
