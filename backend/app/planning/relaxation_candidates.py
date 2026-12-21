"""无解放宽候选：违规项检测、条件副本应用与试算辅助。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from app.planning.budgeting import budget_actual_fen
from app.planning.checks import (
    violates_arrival_before,
    violates_cross_segment_time_order,
    violates_departure_after,
    violates_min_stay,
)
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
    RelaxationSuggestion,
)
from app.planning.transfer import StationTransferPolicy
from app.trips.enums import BudgetMode
from app.trips.schemas import PlanLeg, PlanSegment, ServiceSnapshot, TripPlan


@dataclass(frozen=True)
class RelaxationCandidate:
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


def candidate_order(candidate: RelaxationCandidate) -> tuple[str, int | None, str, int]:
    return (
        candidate.kind.value,
        candidate.segment_position,
        candidate.field,
        candidate.delta,
    )


def budget_candidate(
    plan: TripPlan,
    evaluation: OptionEvaluation,
) -> RelaxationCandidate | None:
    budget = plan.hard_budget
    if budget is None or budget.mode is not BudgetMode.HARD:
        return None
    actual = budget_actual_fen(
        budget,
        segment_costs=evaluation.segment_costs,
        passenger_costs=evaluation.passenger_costs,
        total_price_fen=evaluation.total_price_fen,
        per_passenger_total_fen=evaluation.per_passenger_total_fen,
    )
    if actual is None or actual <= budget.amount_fen:
        return None
    delta = actual - budget.amount_fen
    new_amount = budget.amount_fen + delta
    return RelaxationCandidate(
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


def _time_window_candidates(
    plan_segment: PlanSegment,
    first: ServiceSnapshot,
    last: ServiceSnapshot,
) -> list[RelaxationCandidate]:
    candidates: list[RelaxationCandidate] = []
    constraints = plan_segment.constraints
    if violates_departure_after(first.departure_at, constraints):
        assert constraints.departure_after is not None
        seconds = (constraints.departure_after - first.departure_at).total_seconds()
        delta = max(1, ceil(seconds / 60))
        new_bound = constraints.departure_after - timedelta(minutes=delta)
        candidates.append(
            RelaxationCandidate(
                kind=RelaxationKind.ADVANCE_DEPARTURE_AFTER,
                unit=RelaxationUnit.MINUTES,
                delta=delta,
                field=f"segments[{plan_segment.position}].constraints.departure_after",
                segment_position=plan_segment.position,
                previous_value=constraints.departure_after.isoformat(),
                relaxed_value=new_bound.isoformat(),
                message=f"行程段 {plan_segment.position} 最早出发时间提前 {delta} 分钟",
                new_datetime=new_bound,
            )
        )
    if violates_arrival_before(last.arrival_at, constraints):
        assert constraints.arrival_before is not None
        seconds = (last.arrival_at - constraints.arrival_before).total_seconds()
        delta = max(1, ceil(seconds / 60))
        new_bound = constraints.arrival_before + timedelta(minutes=delta)
        candidates.append(
            RelaxationCandidate(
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
    return candidates


def _min_stay_candidate(
    previous_arrival: datetime | None,
    previous_min_stay: int | None,
    previous_position: int | None,
    first_departure: datetime,
) -> RelaxationCandidate | None:
    if (
        previous_arrival is None
        or previous_min_stay is None
        or previous_position is None
    ):
        return None
    if violates_cross_segment_time_order(previous_arrival, first_departure):
        return None
    if not violates_min_stay(previous_arrival, first_departure, previous_min_stay):
        return None
    needed = (
        previous_arrival
        + timedelta(minutes=previous_min_stay)
        - first_departure
    ).total_seconds()
    raw_delta = max(1, ceil(needed / 60))
    new_stay = max(0, previous_min_stay - raw_delta)
    delta = previous_min_stay - new_stay
    if delta <= 0:
        return None
    return RelaxationCandidate(
        kind=RelaxationKind.REDUCE_MIN_STAY,
        unit=RelaxationUnit.MINUTES,
        delta=delta,
        field=f"segments[{previous_position}].constraints.min_stay_minutes",
        segment_position=previous_position,
        previous_value=str(previous_min_stay),
        relaxed_value=str(new_stay),
        message=f"行程段 {previous_position} 后最短主动停留减少 {delta} 分钟",
        new_int=new_stay,
    )


def violated_candidates(
    plan: TripPlan,
    evaluation: OptionEvaluation,
) -> list[RelaxationCandidate]:
    candidates: list[RelaxationCandidate] = []
    budget = budget_candidate(plan, evaluation)
    if budget is not None:
        candidates.append(budget)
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
        candidates.extend(_time_window_candidates(plan_segment, first, last))
        stay = _min_stay_candidate(
            previous_arrival,
            previous_min_stay,
            previous_position,
            first.departure_at,
        )
        if stay is not None:
            candidates.append(stay)
        previous_arrival = last.arrival_at
        previous_min_stay = plan_segment.constraints.min_stay_minutes
        previous_position = plan_segment.position
    return candidates


def apply_candidates(
    plan: TripPlan,
    candidates: Sequence[RelaxationCandidate],
) -> TripPlan:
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


def trial_candidates(
    plan: TripPlan,
    candidates: Sequence[RelaxationCandidate],
    options_by_segment: Mapping[int, list[list[PlanLeg]]],
    policy: StationTransferPolicy,
) -> list[uuid.UUID]:
    trial_plan = apply_candidates(plan, candidates)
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


def fallback_feasible(
    plan: TripPlan,
    evaluation: OptionEvaluation,
    chosen: Sequence[RelaxationCandidate],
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
    required = violated_candidates(plan, evaluation)
    if not required:
        return False
    chosen_by_group = {item.group_key: item for item in chosen}
    return all(
        item.group_key in chosen_by_group
        and chosen_by_group[item.group_key].delta >= item.delta
        for item in required
    )


def change_from_candidate(candidate: RelaxationCandidate) -> RelaxationChange:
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


def unit_summaries(changes: Sequence[RelaxationChange]) -> list[str]:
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


def suggestion_from_candidates(
    candidates: Sequence[RelaxationCandidate],
    feasible_ids: Sequence[uuid.UUID],
) -> RelaxationSuggestion:
    changes = [change_from_candidate(item) for item in candidates]
    message = "；".join(item.message for item in changes)
    message += f"，可得到 {len(feasible_ids)} 个可行方案。"
    return RelaxationSuggestion(
        changed_condition_count=len(changes),
        changes=changes,
        unit_summaries=unit_summaries(changes),
        resulting_feasible_option_ids=list(feasible_ids),
        message=message,
    )


__all__ = [
    "RelaxationCandidate",
    "apply_candidates",
    "budget_candidate",
    "candidate_order",
    "change_from_candidate",
    "fallback_feasible",
    "suggestion_from_candidates",
    "trial_candidates",
    "unit_summaries",
    "violated_candidates",
]
