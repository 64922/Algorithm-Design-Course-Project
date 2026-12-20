from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from app.planning.composition import compose_option_evaluations
from app.planning.enums import (
    IssueCode,
    OptionVerdict,
    RelaxationKind,
    RelaxationUnit,
)
from app.planning.schemas import (
    OptionEvaluation,
    RelaxationChange,
    RelaxationExplanation,
    RelaxationSuggestion,
)
from app.planning.search import SearchMode, search_options
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetMode, BudgetScope
from app.trips.schemas import BudgetSpec, PlanLeg, TripPlan

_RELAXATION_NOTES = [
    "放宽试算仅作建议，不自动修改用户输入条件；需用户明确同意后才可更新条件。",
    "不同单位（金额、分钟）分别展示，不相加。",
]


@dataclass(frozen=True)
class _Candidate:
    kind: RelaxationKind
    unit: RelaxationUnit
    delta: int
    field: str
    segment_position: int | None
    previous_value: str
    relaxed_value: str
    message: str
    new_datetime: datetime | None = None
    new_int: int | None = None

    @property
    def key(self) -> tuple[str, int | None, str, int]:
        return (
            self.kind.value,
            self.segment_position,
            self.field,
            self.delta,
        )

    @property
    def group_key(self) -> tuple[str, int | None, str]:
        return (self.kind.value, self.segment_position, self.field)


def _budget_actual_fen(
    budget: BudgetSpec,
    evaluation: OptionEvaluation,
) -> int | None:
    if budget.scope is BudgetScope.TRIP_TOTAL:
        return evaluation.total_price_fen
    if budget.scope is BudgetScope.TRIP_PER_PERSON:
        values = [item.total_fen for item in evaluation.passenger_costs]
        if not values or any(value is None for value in values):
            return None
        return max(value for value in values if value is not None)
    segment_costs = {
        item.segment_position: item for item in evaluation.segment_costs
    }
    positions = (
        [budget.segment_position]
        if budget.segment_position is not None
        else sorted(segment_costs)
    )
    if budget.scope is BudgetScope.SEGMENT_TOTAL:
        values = [
            segment_costs[position].total_fen
            if position in segment_costs
            else None
            for position in positions
        ]
    else:
        values = [
            segment_costs[position].per_person_fen
            if position in segment_costs
            else None
            for position in positions
        ]
    if not values or any(value is None for value in values):
        return None
    return max(value for value in values if value is not None)


def _budget_candidate(
    plan: TripPlan,
    evaluation: OptionEvaluation,
) -> _Candidate | None:
    budget = plan.hard_budget
    if budget is None or budget.mode is not BudgetMode.HARD:
        return None
    actual = _budget_actual_fen(budget, evaluation)
    if actual is None or actual <= budget.amount_fen:
        return None
    delta = actual - budget.amount_fen
    new_amount = budget.amount_fen + delta
    return _Candidate(
        kind=RelaxationKind.INCREASE_BUDGET,
        unit=RelaxationUnit.MONEY_FEN,
        delta=delta,
        field="hard_budget.amount_fen",
        segment_position=budget.segment_position,
        previous_value=str(budget.amount_fen),
        relaxed_value=str(new_amount),
        message=f"硬性预算上限增加 {delta} 分（{delta / 100:.2f} 元）",
        new_int=new_amount,
    )


def _violated_candidates(
    plan: TripPlan,
    evaluation: OptionEvaluation,
) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    budget_candidate = _budget_candidate(plan, evaluation)
    if budget_candidate is not None:
        candidates.append(budget_candidate)
    option_segments = {
        segment.segment_position: segment
        for segment in evaluation.option.segments
    }
    ordered = sorted(plan.segments, key=lambda item: item.position)
    previous_arrival: datetime | None = None
    previous_min_stay: int | None = None
    previous_position: int | None = None
    for plan_segment in ordered:
        option_segment = option_segments.get(plan_segment.position)
        if option_segment is None or not option_segment.legs:
            continue
        first = option_segment.legs[0].service_snapshot
        last = option_segment.legs[-1].service_snapshot
        constraints = plan_segment.constraints
        if (
            constraints.departure_after is not None
            and first.departure_at < constraints.departure_after
        ):
            seconds = (constraints.departure_after - first.departure_at).total_seconds()
            delta = max(1, ceil(seconds / 60))
            new_bound = constraints.departure_after - timedelta(minutes=delta)
            candidates.append(
                _Candidate(
                    kind=RelaxationKind.ADVANCE_DEPARTURE_AFTER,
                    unit=RelaxationUnit.MINUTES,
                    delta=delta,
                    field=f"segments[{plan_segment.position}].constraints.departure_after",
                    segment_position=plan_segment.position,
                    previous_value=constraints.departure_after.isoformat(),
                    relaxed_value=new_bound.isoformat(),
                    message=(
                        f"行程段 {plan_segment.position} 最早出发时间提前 {delta} 分钟"
                    ),
                    new_datetime=new_bound,
                )
            )
        if (
            constraints.arrival_before is not None
            and last.arrival_at > constraints.arrival_before
        ):
            seconds = (last.arrival_at - constraints.arrival_before).total_seconds()
            delta = max(1, ceil(seconds / 60))
            new_bound = constraints.arrival_before + timedelta(minutes=delta)
            candidates.append(
                _Candidate(
                    kind=RelaxationKind.EXTEND_ARRIVAL_BEFORE,
                    unit=RelaxationUnit.MINUTES,
                    delta=delta,
                    field=f"segments[{plan_segment.position}].constraints.arrival_before",
                    segment_position=plan_segment.position,
                    previous_value=constraints.arrival_before.isoformat(),
                    relaxed_value=new_bound.isoformat(),
                    message=f"行程段 {plan_segment.position} 最晚到达时间推迟 {delta} 分钟",
                    new_datetime=new_bound,
                )
            )
        if (
            previous_arrival is not None
            and previous_min_stay is not None
            and previous_position is not None
            and first.departure_at >= previous_arrival
            and first.departure_at
            < previous_arrival + timedelta(minutes=previous_min_stay)
        ):
            needed = (
                previous_arrival
                + timedelta(minutes=previous_min_stay)
                - first.departure_at
            ).total_seconds()
            raw_delta = max(1, ceil(needed / 60))
            new_stay = max(0, previous_min_stay - raw_delta)
            delta = previous_min_stay - new_stay
            if delta > 0:
                candidates.append(
                    _Candidate(
                        kind=RelaxationKind.REDUCE_MIN_STAY,
                        unit=RelaxationUnit.MINUTES,
                        delta=delta,
                        field=(
                            f"segments[{previous_position}].constraints.min_stay_minutes"
                        ),
                        segment_position=previous_position,
                        previous_value=str(previous_min_stay),
                        relaxed_value=str(new_stay),
                        message=(
                            f"行程段 {previous_position} 后最短主动停留减少 {delta} 分钟"
                        ),
                        new_int=new_stay,
                    )
                )
        previous_arrival = last.arrival_at
        previous_min_stay = constraints.min_stay_minutes
        previous_position = plan_segment.position
    return candidates


def _apply_candidates(plan: TripPlan, candidates: Sequence[_Candidate]) -> TripPlan:
    segments = []
    for segment in plan.segments:
        updates: dict[str, object] = {}
        for candidate in candidates:
            if candidate.segment_position != segment.position:
                continue
            if (
                candidate.kind is RelaxationKind.ADVANCE_DEPARTURE_AFTER
                and candidate.new_datetime is not None
            ):
                updates["departure_after"] = candidate.new_datetime
            elif (
                candidate.kind is RelaxationKind.EXTEND_ARRIVAL_BEFORE
                and candidate.new_datetime is not None
            ):
                updates["arrival_before"] = candidate.new_datetime
            elif (
                candidate.kind is RelaxationKind.REDUCE_MIN_STAY
                and candidate.new_int is not None
            ):
                updates["min_stay_minutes"] = candidate.new_int
        if updates:
            new_constraints = segment.constraints.model_copy(update=updates)
            segment = segment.model_copy(update={"constraints": new_constraints})
        segments.append(segment)
    hard_budget = plan.hard_budget
    for candidate in candidates:
        if (
            candidate.kind is RelaxationKind.INCREASE_BUDGET
            and hard_budget is not None
            and candidate.new_int is not None
        ):
            hard_budget = hard_budget.model_copy(
                update={"amount_fen": candidate.new_int}
            )
    return plan.model_copy(
        update={"segments": segments, "hard_budget": hard_budget}
    )


def _trial(
    plan: TripPlan,
    candidates: Sequence[_Candidate],
    options_by_segment: Mapping[int, list[list[PlanLeg]]],
    policy: StationTransferPolicy,
) -> list[uuid.UUID]:
    trial_plan = _apply_candidates(plan, candidates)
    evaluations = compose_option_evaluations(
        trial_plan, options_by_segment, policy=policy
    )
    feasible_ids: list[uuid.UUID] = []
    for evaluation in evaluations:
        if evaluation.verdict is not OptionVerdict.FEASIBLE:
            continue
        option_id = evaluation.option.option_id
        if option_id not in feasible_ids:
            feasible_ids.append(option_id)
    return feasible_ids


def _fallback_feasible(
    plan: TripPlan,
    evaluation: OptionEvaluation,
    chosen: Sequence[_Candidate],
) -> bool:
    if evaluation.verdict is not OptionVerdict.CONFLICT:
        return False
    conflict_codes = {issue.code for issue in evaluation.conflicts}
    relaxable_codes = {
        IssueCode.HARD_BUDGET_EXCEEDED,
        IssueCode.TIME_WINDOW_VIOLATION,
        IssueCode.MIN_STAY_NOT_SATISFIED,
    }
    if not conflict_codes or not conflict_codes <= relaxable_codes:
        return False
    required = _violated_candidates(plan, evaluation)
    if not required:
        return False
    chosen_by_group = {item.group_key: item for item in chosen}
    return all(
        item.group_key in chosen_by_group
        and chosen_by_group[item.group_key].delta >= item.delta
        for item in required
    )


def _change(candidate: _Candidate) -> RelaxationChange:
    return RelaxationChange(
        kind=candidate.kind,
        unit=candidate.unit,
        delta=candidate.delta,
        field=candidate.field,
        segment_position=candidate.segment_position,
        previous_value=candidate.previous_value,
        relaxed_value=candidate.relaxed_value,
        message=candidate.message,
    )


def _unit_summaries(changes: Sequence[RelaxationChange]) -> list[str]:
    lines: list[str] = []
    money = [item for item in changes if item.unit is RelaxationUnit.MONEY_FEN]
    if money:
        lines.append(
            "金额："
            + "；".join(
                f"增加 {item.delta} 分（{item.delta / 100:.2f} 元）"
                for item in money
            )
        )
    minutes = [item for item in changes if item.unit is RelaxationUnit.MINUTES]
    if minutes:
        lines.append("时间：" + "；".join(item.message for item in minutes))
    return lines


def _suggestion(
    candidates: Sequence[_Candidate],
    feasible_ids: Sequence[uuid.UUID],
) -> RelaxationSuggestion:
    changes = [_change(item) for item in candidates]
    summaries = _unit_summaries(changes)
    message = "；".join(item.message for item in changes)
    message += f"，可得到 {len(feasible_ids)} 个可行方案。"
    return RelaxationSuggestion(
        changed_condition_count=len(changes),
        changes=changes,
        unit_summaries=summaries,
        resulting_feasible_option_ids=list(feasible_ids),
        message=message,
    )


def _candidate_order(candidate: _Candidate) -> tuple[str, int | None, str, int]:
    return (
        candidate.kind.value,
        candidate.segment_position,
        candidate.field,
        candidate.delta,
    )


def build_relaxation_explanation(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    *,
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None,
    policy: StationTransferPolicy | None = None,
) -> RelaxationExplanation:
    resolved_policy = policy or StationTransferPolicy()
    notes = list(_RELAXATION_NOTES)
    if options_by_segment is None:
        notes.append(
            "未提供候选树，放宽结果基于已提供评估推断，未重新搜索复核；未修改用户输入条件。"
        )
        diagnosis = list(evaluations)

        def trial(candidates: Sequence[_Candidate]) -> list[uuid.UUID]:
            feasible_ids: list[uuid.UUID] = []
            for evaluation in evaluations:
                if not _fallback_feasible(plan, evaluation, candidates):
                    continue
                option_id = evaluation.option.option_id
                if option_id not in feasible_ids:
                    feasible_ids.append(option_id)
            return feasible_ids

    else:
        diagnosis = search_options(
            plan,
            options_by_segment,
            policy=resolved_policy,
            mode=SearchMode.P0,
        ).evaluations
        if not diagnosis:
            diagnosis = list(evaluations)

        def trial(candidates: Sequence[_Candidate]) -> list[uuid.UUID]:
            return _trial(
                plan, candidates, options_by_segment, resolved_policy
            )

    unique_single: dict[tuple[str, int | None, str, int], _Candidate] = {}
    per_evaluation: list[list[_Candidate]] = []
    for evaluation in diagnosis:
        candidates = _violated_candidates(plan, evaluation)
        per_evaluation.append(candidates)
        for candidate in candidates:
            unique_single.setdefault(candidate.key, candidate)

    valid_single: dict[tuple[str, int | None, str], tuple[_Candidate, list[uuid.UUID]]] = {}
    for candidate in sorted(unique_single.values(), key=_candidate_order):
        feasible_ids = trial([candidate])
        if not feasible_ids:
            continue
        group = candidate.group_key
        current = valid_single.get(group)
        if current is None or candidate.delta < current[0].delta:
            valid_single[group] = (candidate, feasible_ids)

    suggestions: list[RelaxationSuggestion] = []
    if valid_single:
        for _group, (candidate, feasible_ids) in sorted(
            valid_single.items(), key=lambda item: _candidate_order(item[1][0])
        ):
            suggestions.append(_suggestion([candidate], feasible_ids))
    else:
        pair_key = tuple[tuple[str, int | None, str, int], ...]
        pair_records: dict[pair_key, tuple[list[_Candidate], list[uuid.UUID]]] = {}
        for candidates in per_evaluation:
            if len(candidates) < 2:
                continue
            for first_index in range(len(candidates)):
                for second_index in range(first_index + 1, len(candidates)):
                    pair = [
                        candidates[first_index],
                        candidates[second_index],
                    ]
                    pair.sort(key=_candidate_order)
                    signature = (pair[0].key, pair[1].key)
                    if signature in pair_records:
                        continue
                    feasible_ids = trial(pair)
                    if feasible_ids:
                        pair_records[signature] = (pair, feasible_ids)
        ordered_pairs = sorted(
            pair_records.values(),
            key=lambda item: tuple(_candidate_order(candidate) for candidate in item[0]),
        )
        for pair, feasible_ids in ordered_pairs:
            suggestions.append(_suggestion(pair, feasible_ids))

    money_deltas = [
        change.delta
        for suggestion in suggestions
        for change in suggestion.changes
        if change.unit is RelaxationUnit.MONEY_FEN
    ]
    time_deltas = [
        change.delta
        for suggestion in suggestions
        for change in suggestion.changes
        if change.unit is RelaxationUnit.MINUTES
    ]
    minimum_budget = min(money_deltas) if money_deltas else None
    minimum_time = min(time_deltas) if time_deltas else None
    budget_display = (
        f"{minimum_budget} 分（{minimum_budget / 100:.2f} 元）"
        if minimum_budget is not None
        else None
    )
    time_display = f"{minimum_time} 分钟" if minimum_time is not None else None
    if not suggestions:
        notes.append(
            "已逐项及双项试算，未找到仅靠放宽预算或时间窗即可满足当前候选范围的方案；"
            "需检查其他条件，未修改用户输入条件。"
        )
    return RelaxationExplanation(
        data_sufficient=True,
        suggestions=suggestions,
        minimum_budget_increment_fen=minimum_budget,
        minimum_time_adjustment_minutes=minimum_time,
        budget_increment_display=budget_display,
        time_adjustment_display=time_display,
        notes=notes,
    )


__all__ = ["build_relaxation_explanation"]
