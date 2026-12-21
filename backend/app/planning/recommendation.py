"""Pareto 多目标推荐入口与无解/信息不足状态判定。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.planning.enums import OptionVerdict, RecommendationStatus
from app.planning.recommendation_core import (
    DISCLAIMER,
    RECOMMENDATION_NOTES,
    _disclaimer,
    _notes,
    build_feasible_result,
    collect_information_gaps,
    has_candidate_tree,
)
from app.planning.relaxations import build_relaxation_explanation
from app.planning.schemas import (
    OptionEvaluation,
    RecommendationPreferences,
    RecommendationResult,
)
from app.planning.scoring import PROFILE_WEIGHTS
from app.planning.transfer import StationTransferPolicy
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
from app.trips.schemas import PlanLeg, TripPlan

_MISSING_CANDIDATE_MESSAGE = (
    "信息不足：已查范围内缺少可核验候选或查询覆盖不足，待核实。"
)
_DEFAULT_INFORMATION_GAP = "信息不足：存在待核实项，暂无法确认结论。"


def recommend_trip_plan(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    *,
    preferences: RecommendationPreferences | None = None,
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None = None,
    policy: StationTransferPolicy | None = None,
    information_gaps: Sequence[str] = (),
    source: DataSource = SOURCE_LOCAL_SIMULATED,
) -> RecommendationResult:
    resolved = preferences or RecommendationPreferences()
    feasible = [
        item for item in evaluations if item.verdict is OptionVerdict.FEASIBLE
    ]
    if feasible:
        return build_feasible_result(
            plan, evaluations, resolved, information_gaps, source=source
        )
    gaps = collect_information_gaps(evaluations, information_gaps)
    candidate_tree = has_candidate_tree(plan, options_by_segment)
    missing_candidates = not evaluations and not candidate_tree
    has_unverified = any(
        item.verdict is OptionVerdict.UNVERIFIED for item in evaluations
    )
    # 有候选树但空评估可能是硬约束剪枝（数据充分）；无候选树且空评估才是覆盖不足。
    insufficient = bool(gaps) or has_unverified or missing_candidates
    if insufficient:
        if missing_candidates and _MISSING_CANDIDATE_MESSAGE not in gaps:
            gaps.append(_MISSING_CANDIDATE_MESSAGE)
        if not gaps:
            gaps.append(_DEFAULT_INFORMATION_GAP)
        status = RecommendationStatus.INSUFFICIENT_INFORMATION
        notes = _notes(source) + [
            "存在待核实、未知或覆盖不足信息，不给出确定不可行结论；"
            "请补全条件或核实数据后重试。"
        ]
        relaxation = None
        reported_gaps = gaps
    else:
        status = RecommendationStatus.NO_SOLUTION
        relaxation = build_relaxation_explanation(
            plan,
            evaluations,
            options_by_segment=options_by_segment,
            policy=policy,
        )
        notes = _notes(source)
        reported_gaps = []
    return RecommendationResult(
        plan_id=plan.id,
        plan_revision=plan.revision,
        profile=resolved.profile,
        status=status,
        feasible_count=0,
        pareto_option_ids=[],
        profile_best=[],
        recommended=[],
        relaxation=relaxation,
        information_gaps=reported_gaps,
        notes=notes,
        disclaimer=_disclaimer(source),
    )


__all__ = [
    "DISCLAIMER",
    "PROFILE_WEIGHTS",
    "RECOMMENDATION_NOTES",
    "recommend_trip_plan",
]
