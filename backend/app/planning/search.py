from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from app.planning.checks import (
    check_cross_segment_constraints,
    check_segment_constraints,
)
from app.planning.constraints import evaluate_option
from app.planning.enums import OptionVerdict
from app.planning.schemas import OptionEvaluation, OptionSegment, PlanOption
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetMode, BudgetScope
from app.trips.schemas import BudgetSpec, PlanLeg, PlanSegment, TripPlan

RankKey = tuple[int, ...]
RankFunction = Callable[[OptionEvaluation], RankKey]
LegSignature = tuple[int, str, str, str]
OptionSignature = tuple[tuple[LegSignature, ...], ...]
_MISSING_RANK = 10**18


class SearchMode(StrEnum):
    """仅供内部搜索与离线实验使用；生产规划固定复用 P2。"""

    P0 = "P0"
    P1 = "P1"
    P2 = "P2"


@dataclass(frozen=True)
class SearchMetrics:
    visited_nodes: int
    examined_candidates: int
    pruned_branches: int
    evaluated_leaves: int


@dataclass(frozen=True)
class SearchOutcome:
    mode: SearchMode
    evaluations: list[OptionEvaluation]
    metrics: SearchMetrics
    locked_positions: tuple[int, ...] = ()


def _leg_signature(leg: PlanLeg) -> LegSignature:
    snapshot = leg.service_snapshot
    return (
        leg.position,
        leg.seat_type.value,
        snapshot.train_number,
        str(snapshot.candidate_id),
    )


def _segment_signature(legs: list[PlanLeg]) -> tuple[LegSignature, ...]:
    return tuple(_leg_signature(leg) for leg in sorted(legs, key=lambda item: item.position))


def option_signature(option: PlanOption) -> OptionSignature:
    return tuple(
        _segment_signature(segment.legs)
        for segment in sorted(option.segments, key=lambda item: item.segment_position)
    )


def default_rank_key(evaluation: OptionEvaluation) -> RankKey:
    """#16 最小确定性评分口径：票价优先、总耗时其次；#17 将替换为五维加权评分。"""
    price = evaluation.total_price_fen
    travel = evaluation.total_travel_minutes
    return (
        price if price is not None else _MISSING_RANK,
        travel if travel is not None else _MISSING_RANK,
    )


def rank_feasible(
    evaluations: Sequence[OptionEvaluation],
    *,
    rank_key: RankFunction = default_rank_key,
) -> list[OptionEvaluation]:
    feasible = [
        evaluation
        for evaluation in evaluations
        if evaluation.verdict is OptionVerdict.FEASIBLE
    ]
    return sorted(
        feasible,
        key=lambda evaluation: (
            rank_key(evaluation),
            option_signature(evaluation.option),
            str(evaluation.option.option_id),
        ),
    )


def select_best(
    evaluations: Sequence[OptionEvaluation],
    *,
    rank_key: RankFunction = default_rank_key,
) -> OptionEvaluation | None:
    ranked = rank_feasible(evaluations, rank_key=rank_key)
    return ranked[0] if ranked else None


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


def _effective_options(
    segments: list[PlanSegment],
    options_by_segment: Mapping[int, list[list[PlanLeg]]],
) -> tuple[dict[int, list[list[PlanLeg]]], tuple[int, ...]]:
    effective: dict[int, list[list[PlanLeg]]] = {}
    locked: list[int] = []
    for segment in segments:
        if segment.legs:
            effective[segment.position] = [segment.legs]
            locked.append(segment.position)
        else:
            effective[segment.position] = list(options_by_segment.get(segment.position, []))
    return effective, tuple(locked)


def _evaluate_leaf(
    plan: TripPlan,
    positions: list[int],
    chosen: list[list[PlanLeg]],
    policy: StationTransferPolicy,
) -> OptionEvaluation:
    option_segments = [
        OptionSegment(segment_position=position, legs=legs)
        for position, legs in zip(positions, chosen, strict=True)
    ]
    return evaluate_option(plan, option_segments, policy=policy)


def _candidate_has_hard_conflict(
    segments_by_position: Mapping[int, PlanSegment],
    positions: list[int],
    index: int,
    chosen: list[list[PlanLeg]],
    legs: list[PlanLeg],
    *,
    passenger_count: int,
    policy: StationTransferPolicy,
    check_segment: bool,
) -> bool:
    position = positions[index]
    segment = segments_by_position[position]
    if index > 0 and check_cross_segment_constraints(
        segments_by_position[positions[index - 1]],
        chosen[-1],
        segment,
        legs,
    ):
        return True
    if check_segment:
        conflicts, _pending = check_segment_constraints(
            segment,
            legs,
            passenger_count=passenger_count,
            policy=policy,
        )
        if conflicts:
            return True
    return False


def _local_greedy_key(
    position: int,
    legs: list[PlanLeg],
) -> tuple[int, int, int, tuple[LegSignature, ...]]:
    price = _per_person_cost(legs)
    duration = sum(leg.service_snapshot.duration_minutes for leg in legs)
    if len(legs) == 2:
        wait_seconds = int(
            (
                legs[1].service_snapshot.departure_at - legs[0].service_snapshot.arrival_at
            ).total_seconds()
        )
        if wait_seconds >= 0:
            duration += wait_seconds // 60
    return (
        0 if price is not None else 1,
        price if price is not None else 0,
        duration,
        _segment_signature(legs),
    )


def search_options(
    plan: TripPlan,
    options_by_segment: Mapping[int, list[list[PlanLeg]]],
    *,
    policy: StationTransferPolicy | None = None,
    mode: SearchMode = SearchMode.P2,
) -> SearchOutcome:
    """在同一候选树上运行 P0 完整枚举、P1 逐段贪心或 P2 剪枝 DFS。"""
    resolved_policy = policy or StationTransferPolicy()
    ordered_segments = sorted(plan.segments, key=lambda item: item.position)
    positions = [segment.position for segment in ordered_segments]
    segments_by_position = {segment.position: segment for segment in ordered_segments}
    effective, locked_positions = _effective_options(ordered_segments, options_by_segment)
    if any(not effective[position] for position in positions):
        return SearchOutcome(
            mode=mode,
            evaluations=[],
            metrics=SearchMetrics(
                visited_nodes=1,
                examined_candidates=0,
                pruned_branches=0,
                evaluated_leaves=0,
            ),
            locked_positions=locked_positions,
        )

    if mode is SearchMode.P0:
        evaluations: list[OptionEvaluation] = []
        visited = 1
        examined = 0
        leaves = 0

        def _visit_p0(index: int, chosen: list[list[PlanLeg]]) -> None:
            nonlocal visited, examined, leaves
            if index == len(positions):
                leaves += 1
                evaluations.append(
                    _evaluate_leaf(plan, positions, chosen, resolved_policy)
                )
                return
            position = positions[index]
            for legs in effective[position]:
                examined += 1
                visited += 1
                chosen.append(legs)
                _visit_p0(index + 1, chosen)
                chosen.pop()

        _visit_p0(0, [])
        return SearchOutcome(
            mode=mode,
            evaluations=evaluations,
            metrics=SearchMetrics(
                visited_nodes=visited,
                examined_candidates=examined,
                pruned_branches=0,
                evaluated_leaves=leaves,
            ),
            locked_positions=locked_positions,
        )

    if mode is SearchMode.P1:
        greedy_chosen: list[list[PlanLeg]] = []
        visited = 1
        examined = 0
        pruned = 0
        for index, position in enumerate(positions):
            viable: list[list[PlanLeg]] = []
            for legs in effective[position]:
                examined += 1
                if _candidate_has_hard_conflict(
                    segments_by_position,
                    positions,
                    index,
                    greedy_chosen,
                    legs,
                    passenger_count=len(plan.passengers),
                    policy=resolved_policy,
                    check_segment=True,
                ):
                    pruned += 1
                    continue
                viable.append(legs)
            if not viable:
                return SearchOutcome(
                    mode=mode,
                    evaluations=[],
                    metrics=SearchMetrics(
                        visited_nodes=visited,
                        examined_candidates=examined,
                        pruned_branches=pruned,
                        evaluated_leaves=0,
                    ),
                    locked_positions=locked_positions,
                )
            best_local = min(
                viable, key=lambda legs: _local_greedy_key(position, legs)
            )
            greedy_chosen.append(best_local)
            visited += 1
        leaf = _evaluate_leaf(plan, positions, greedy_chosen, resolved_policy)
        return SearchOutcome(
            mode=mode,
            evaluations=[leaf],
            metrics=SearchMetrics(
                visited_nodes=visited,
                examined_candidates=examined,
                pruned_branches=pruned,
                evaluated_leaves=1,
            ),
            locked_positions=locked_positions,
        )

    rule = _budget_rule(plan)
    per_person_by_position = {
        position: [_per_person_cost(legs) for legs in effective[position]]
        for position in positions
    }
    if rule is None:
        costs_by_position = per_person_by_position
    else:
        costs_by_position = {
            position: [rule.cost_for(value) for value in per_person_by_position[position]]
            for position in positions
        }
    suffix_minimums = (
        _suffix_minimums(positions, costs_by_position)
        if rule is not None
        and rule.scope in {BudgetScope.TRIP_TOTAL, BudgetScope.TRIP_PER_PERSON}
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
                None
                if any(cost is None for cost in costs)
                else min(cost for cost in costs if cost is not None)
            )

    def _budget_prune(next_index: int, chosen_costs: dict[int, int | None]) -> bool:
        if rule is None or next_index >= len(positions):
            return False
        if rule.scope in {BudgetScope.TRIP_TOTAL, BudgetScope.TRIP_PER_PERSON}:
            if any(cost is None for cost in chosen_costs.values()):
                return False
            assert suffix_minimums is not None
            suffix = suffix_minimums[next_index]
            if suffix is None:
                return False
            selected = sum(
                cost for cost in chosen_costs.values() if cost is not None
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
            if position in chosen_costs:
                cost = chosen_costs[position]
                if cost is not None and cost > rule.limit_fen:
                    return True
            elif position in remaining_positions:
                minimum = segment_minimums.get(position)
                if minimum is not None and minimum > rule.limit_fen:
                    return True
        return False

    evaluations = []
    visited = 1
    examined = 0
    pruned = 0
    leaves = 0
    p2_chosen: list[list[PlanLeg]] = []
    chosen_costs: dict[int, int | None] = {}

    def _visit_p2(index: int) -> None:
        nonlocal visited, examined, pruned, leaves
        if index == len(positions):
            leaves += 1
            evaluations.append(
                _evaluate_leaf(plan, positions, p2_chosen, resolved_policy)
            )
            return
        position = positions[index]
        for option_index, legs in enumerate(effective[position]):
            examined += 1
            # 最后一段只在完整叶节点由 evaluate_option 复核，保留 W04 既有冲突解释输出。
            if _candidate_has_hard_conflict(
                segments_by_position,
                positions,
                index,
                p2_chosen,
                legs,
                passenger_count=len(plan.passengers),
                policy=resolved_policy,
                check_segment=index + 1 < len(positions),
            ):
                pruned += 1
                continue
            p2_chosen.append(legs)
            chosen_costs[position] = costs_by_position[position][option_index]
            if _budget_prune(index + 1, chosen_costs):
                pruned += 1
            else:
                visited += 1
                _visit_p2(index + 1)
            del chosen_costs[position]
            p2_chosen.pop()

    _visit_p2(0)
    return SearchOutcome(
        mode=mode,
        evaluations=evaluations,
        metrics=SearchMetrics(
            visited_nodes=visited,
            examined_candidates=examined,
            pruned_branches=pruned,
            evaluated_leaves=leaves,
        ),
        locked_positions=locked_positions,
    )


__all__ = [
    "RankFunction",
    "RankKey",
    "SearchMetrics",
    "SearchMode",
    "SearchOutcome",
    "default_rank_key",
    "option_signature",
    "rank_feasible",
    "search_options",
    "select_best",
]
