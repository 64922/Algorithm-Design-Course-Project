from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from app.planning.constraints import evaluate_option
from app.planning.schemas import OptionEvaluation, OptionSegment
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetMode, BudgetScope
from app.trips.schemas import BudgetSpec, PlanLeg, SegmentConstraints, TripPlan


def _per_person_cost(legs: list[PlanLeg]) -> int | None:
    prices = [leg.price_fen for leg in legs]
    if any(price is None for price in prices):
        return None
    return sum(price for price in prices if price is not None)


@dataclass(frozen=True)
class _BudgetRule:
    scope: BudgetScope
    limit_fen: int
    passenger_count: int
    segment_position: int | None

    def cost_for(self, per_person: int | None) -> int | None:
        if per_person is None:
            return None
        if self.scope in {BudgetScope.TRIP_TOTAL, BudgetScope.SEGMENT_TOTAL}:
            return per_person * self.passenger_count
        return per_person


def _budget_rule(plan: TripPlan) -> _BudgetRule | None:
    hard_budget: BudgetSpec | None = plan.hard_budget
    if hard_budget is None or hard_budget.mode is not BudgetMode.HARD:
        return None
    return _BudgetRule(
        scope=hard_budget.scope,
        limit_fen=hard_budget.amount_fen,
        passenger_count=len(plan.passengers),
        segment_position=hard_budget.segment_position,
    )


def _suffix_minimums(
    positions: list[int],
    costs_by_position: dict[int, list[int | None]],
) -> list[int | None]:
    suffix: list[int | None] = [0] * (len(positions) + 1)
    for index in range(len(positions) - 1, -1, -1):
        costs = costs_by_position[positions[index]]
        next_value = suffix[index + 1]
        if any(cost is None for cost in costs) or next_value is None:
            suffix[index] = None
        else:
            known: list[int] = [cost for cost in costs if cost is not None]
            suffix[index] = min(known) + next_value
    return suffix


def _prefix_time_violation(
    constraints: SegmentConstraints,
    previous_legs: list[PlanLeg] | None,
    next_legs: list[PlanLeg],
) -> bool:
    if previous_legs is None:
        return False
    previous_arrival = previous_legs[-1].service_snapshot.arrival_at
    next_departure = next_legs[0].service_snapshot.departure_at
    if next_departure < previous_arrival:
        return True
    if constraints.min_stay_minutes is not None and next_departure < (
        previous_arrival + timedelta(minutes=constraints.min_stay_minutes)
    ):
        return True
    return False


def compose_option_evaluations(
    plan: TripPlan,
    options_by_segment: dict[int, list[list[PlanLeg]]],
    *,
    policy: StationTransferPolicy,
) -> list[OptionEvaluation]:
    """按行程段顺序深度优先组合；前缀剪枝可确定的违例与硬预算超限分支。"""
    ordered_segments = sorted(plan.segments, key=lambda item: item.position)
    positions = [segment.position for segment in ordered_segments]
    segments_by_position = {segment.position: segment for segment in ordered_segments}
    if any(not options_by_segment.get(position) for position in positions):
        return []
    rule = _budget_rule(plan)
    costs_by_position: dict[int, list[int | None]] = {}
    per_person_by_position: dict[int, list[int | None]] = {}
    for position in positions:
        per_person_values = [
            _per_person_cost(legs) for legs in options_by_segment[position]
        ]
        per_person_by_position[position] = per_person_values
        if rule is None:
            costs_by_position[position] = per_person_values
        else:
            costs_by_position[position] = [
                rule.cost_for(value) for value in per_person_values
            ]
    suffix_minimums = (
        _suffix_minimums(positions, costs_by_position)
        if rule is not None and rule.scope in {BudgetScope.TRIP_TOTAL, BudgetScope.TRIP_PER_PERSON}
        else None
    )
    segment_minimums: dict[int, int | None] = {}
    if rule is not None and rule.scope in {
        BudgetScope.SEGMENT_TOTAL,
        BudgetScope.SEGMENT_PER_PERSON,
    }:
        for position in positions:
            costs = costs_by_position[position]
            segment_minimums[position] = (
                None if any(cost is None for cost in costs) else min(
                    cost for cost in costs if cost is not None
                )
            )
    evaluations: list[OptionEvaluation] = []

    def _budget_prune(
        next_index: int,
        chosen_positions: dict[int, int | None],
    ) -> bool:
        if rule is None or next_index >= len(positions):
            return False
        if rule.scope in {BudgetScope.TRIP_TOTAL, BudgetScope.TRIP_PER_PERSON}:
            if any(cost is None for cost in chosen_positions.values()):
                return False
            assert suffix_minimums is not None
            suffix = suffix_minimums[next_index]
            if suffix is None:
                return False
            selected = sum(
                cost for cost in chosen_positions.values() if cost is not None
            )
            return selected + suffix > rule.limit_fen
        targets = (
            [rule.segment_position]
            if rule.segment_position is not None
            else positions
        )
        remaining_positions = positions[next_index:]
        for position in targets:
            assert position is not None
            if position in chosen_positions:
                cost = chosen_positions[position]
                if cost is not None and cost > rule.limit_fen:
                    return True
            elif position in remaining_positions:
                minimum = segment_minimums.get(position)
                if minimum is not None and minimum > rule.limit_fen:
                    return True
        return False

    def _visit(
        index: int,
        chosen: list[list[PlanLeg]],
        chosen_costs: dict[int, int | None],
    ) -> None:
        if index == len(positions):
            option_segments = [
                OptionSegment(segment_position=position, legs=legs)
                for position, legs in zip(positions, chosen, strict=True)
            ]
            evaluations.append(evaluate_option(plan, option_segments, policy=policy))
            return
        position = positions[index]
        previous_legs = chosen[-1] if chosen else None
        previous_segment = segments_by_position[positions[index - 1]] if index > 0 else None
        for option_index, legs in enumerate(options_by_segment[position]):
            if previous_segment is not None and _prefix_time_violation(
                previous_segment.constraints, previous_legs, legs
            ):
                continue
            chosen.append(legs)
            chosen_costs[position] = costs_by_position[position][option_index]
            if not _budget_prune(index + 1, chosen_costs):
                _visit(index + 1, chosen, chosen_costs)
            del chosen_costs[position]
            chosen.pop()

    _visit(0, [], {})
    return evaluations


__all__ = ["compose_option_evaluations"]
