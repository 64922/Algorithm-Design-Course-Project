"""无解时逐项、再双项放宽试算与解释（不修改用户输入条件）。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence

from app.planning.enums import RelaxationUnit
from app.planning.relaxation_candidates import (
    RelaxationCandidate,
    candidate_order,
    fallback_feasible,
    suggestion_from_candidates,
    trial_candidates,
    violated_candidates,
)
from app.planning.schemas import (
    OptionEvaluation,
    RelaxationExplanation,
    RelaxationSuggestion,
)
from app.planning.search import SearchMode, search_options
from app.planning.transfer import StationTransferPolicy
from app.trips.schemas import PlanLeg, TripPlan

_RELAXATION_NOTES = [
    "放宽试算仅作建议，不自动修改用户输入条件；需用户明确同意后才可更新条件。",
    "不同单位（金额、分钟）分别展示，不相加。",
]
TrialFunction = Callable[[Sequence[RelaxationCandidate]], list[uuid.UUID]]


def _build_trial(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None,
    policy: StationTransferPolicy,
) -> tuple[list[str], list[OptionEvaluation], TrialFunction]:
    notes = list(_RELAXATION_NOTES)
    if options_by_segment is None:
        notes.append(
            "未提供候选树，放宽结果基于已提供评估推断，未重新搜索复核；未修改用户输入条件。"
        )
        diagnosis = list(evaluations)

        def fallback_trial(
            candidates: Sequence[RelaxationCandidate],
        ) -> list[uuid.UUID]:
            feasible_ids: list[uuid.UUID] = []
            for evaluation in evaluations:
                if not fallback_feasible(plan, evaluation, candidates):
                    continue
                option_id = evaluation.option.option_id
                if option_id not in feasible_ids:
                    feasible_ids.append(option_id)
            return feasible_ids

        return notes, diagnosis, fallback_trial

    diagnosis = search_options(
        plan,
        options_by_segment,
        policy=policy,
        mode=SearchMode.P0,
    ).evaluations
    if not diagnosis:
        diagnosis = list(evaluations)

    def exact_trial(candidates: Sequence[RelaxationCandidate]) -> list[uuid.UUID]:
        return trial_candidates(plan, candidates, options_by_segment, policy)

    return notes, diagnosis, exact_trial


def _single_suggestions(
    unique_single: dict[tuple[str, int | None, str, int], RelaxationCandidate],
    trial: TrialFunction,
) -> list[RelaxationSuggestion]:
    valid_single: dict[
        tuple[str, int | None, str], tuple[RelaxationCandidate, list[uuid.UUID]]
    ] = {}
    for candidate in sorted(unique_single.values(), key=candidate_order):
        feasible_ids = trial([candidate])
        if not feasible_ids:
            continue
        group = candidate.group_key
        current = valid_single.get(group)
        if current is None or candidate.delta < current[0].delta:
            valid_single[group] = (candidate, feasible_ids)
    return [
        suggestion_from_candidates([candidate], feasible_ids)
        for _group, (candidate, feasible_ids) in sorted(
            valid_single.items(), key=lambda item: candidate_order(item[1][0])
        )
    ]


def _pair_suggestions(
    per_evaluation: list[list[RelaxationCandidate]],
    trial: TrialFunction,
) -> list[RelaxationSuggestion]:
    pair_key = tuple[tuple[str, int | None, str, int], ...]
    pair_records: dict[pair_key, tuple[list[RelaxationCandidate], list[uuid.UUID]]] = {}
    for candidates in per_evaluation:
        if len(candidates) < 2:
            continue
        for first_index in range(len(candidates)):
            for second_index in range(first_index + 1, len(candidates)):
                pair = [candidates[first_index], candidates[second_index]]
                pair.sort(key=candidate_order)
                signature = (pair[0].key, pair[1].key)
                if signature in pair_records:
                    continue
                feasible_ids = trial(pair)
                if feasible_ids:
                    pair_records[signature] = (pair, feasible_ids)
    ordered_pairs = sorted(
        pair_records.values(),
        key=lambda item: tuple(candidate_order(candidate) for candidate in item[0]),
    )
    return [
        suggestion_from_candidates(pair, feasible_ids)
        for pair, feasible_ids in ordered_pairs
    ]


def build_relaxation_explanation(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    *,
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None,
    policy: StationTransferPolicy | None = None,
) -> RelaxationExplanation:
    resolved_policy = policy or StationTransferPolicy()
    notes, diagnosis, trial = _build_trial(
        plan, evaluations, options_by_segment, resolved_policy
    )
    unique_single: dict[tuple[str, int | None, str, int], RelaxationCandidate] = {}
    per_evaluation: list[list[RelaxationCandidate]] = []
    for evaluation in diagnosis:
        candidates = violated_candidates(plan, evaluation)
        per_evaluation.append(candidates)
        for candidate in candidates:
            unique_single.setdefault(candidate.key, candidate)
    suggestions = _single_suggestions(unique_single, trial)
    if not suggestions:
        suggestions = _pair_suggestions(per_evaluation, trial)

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
