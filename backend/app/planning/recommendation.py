from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from app.planning.enums import (
    OptionVerdict,
    PreferenceProfile,
    RecommendationStatus,
    RecommendationTag,
    ScoreDimension,
)
from app.planning.relaxations import build_relaxation_explanation
from app.planning.schemas import (
    OptionEvaluation,
    ProfileBest,
    RecommendationPreferences,
    RecommendationReason,
    RecommendationResult,
    RecommendedOption,
)
from app.planning.scoring import (
    PROFILE_LABELS,
    PROFILE_TAGS,
    PROFILE_WEIGHTS,
    ScoredEvaluation,
    conditions_for,
    score_feasible_options,
)
from app.planning.search import OptionSignature, option_signature
from app.planning.transfer import StationTransferPolicy
from app.trips.schemas import PlanLeg, TripPlan

DISCLAIMER = (
    "结果仅基于当前已查候选范围与 LOCAL_SIMULATED 本地模拟数据，"
    "不代表实时余票或全网最优，不宣称全网最优。"
)
RECOMMENDATION_NOTES = [
    "推荐与得分仅基于当前已查候选范围与 LOCAL_SIMULATED 本地数据，不宣称全网最优。",
    "价格与总耗时在可行集上反向归一化，常量项同分不除零；未表达偏好不扣分。",
    "放宽试算仅作建议，不自动修改用户条件；金额与分钟分别展示，不相加。",
]


@dataclass
class _Entry:
    scored: ScoredEvaluation
    tags: list[RecommendationTag] = field(default_factory=list)
    reasons: list[RecommendationReason] = field(default_factory=list)

    @property
    def evaluation(self) -> OptionEvaluation:
        return self.scored.evaluation

    @property
    def option_id(self) -> str:
        return str(self.scored.evaluation.option.option_id)

    @property
    def signature(self) -> OptionSignature:
        return option_signature(self.scored.evaluation.option)


def _score_value(entry: _Entry, profile: PreferenceProfile) -> Fraction:
    return entry.scored.scores[profile]


def _profile_order_key(
    entry: _Entry, profile: PreferenceProfile
) -> tuple[Fraction, Fraction, OptionSignature, str]:
    return (
        -_score_value(entry, profile),
        -_score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def _cheapest_key(
    entry: _Entry,
) -> tuple[int, Fraction, OptionSignature, str]:
    price = entry.evaluation.total_price_fen
    return (
        price if price is not None else 10**18,
        -_score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def _fastest_key(
    entry: _Entry,
) -> tuple[int, Fraction, OptionSignature, str]:
    duration = entry.evaluation.total_travel_minutes
    return (
        duration if duration is not None else 10**18,
        -_score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def _dominates(left: _Entry, right: _Entry) -> bool:
    left_u = left.scored.utilities
    right_u = right.scored.utilities
    return all(left_u[dim] >= right_u[dim] for dim in ScoreDimension) and any(
        left_u[dim] > right_u[dim] for dim in ScoreDimension
    )


def _pareto_front(entries: list[_Entry]) -> list[_Entry]:
    return [
        entry
        for entry in entries
        if not any(
            other is not entry and _dominates(other, entry) for other in entries
        )
    ]


def _format_yuan(fen: int) -> str:
    return f"{fen / 100:.2f}"


def _add_tag(entry: _Entry, tag: RecommendationTag, reason: RecommendationReason) -> None:
    if tag not in entry.tags:
        entry.tags.append(tag)
    if all(existing.code != reason.code for existing in entry.reasons):
        entry.reasons.append(reason)


def _collect_information_gaps(
    evaluations: Sequence[OptionEvaluation],
    extra: Sequence[str],
) -> list[str]:
    gaps: list[str] = []
    for item in extra:
        if item and item not in gaps:
            gaps.append(item)
    for evaluation in evaluations:
        if evaluation.verdict is not OptionVerdict.UNVERIFIED:
            continue
        for issue in evaluation.pending:
            text = f"待核实：{issue.message}"
            if text not in gaps:
                gaps.append(text)
    return gaps


def _has_candidate_tree(
    plan: TripPlan,
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None,
) -> bool:
    if options_by_segment is None:
        return False
    for segment in plan.segments:
        if segment.legs:
            continue
        if not options_by_segment.get(segment.position):
            return False
    return True


def _build_feasible_result(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    preferences: RecommendationPreferences,
    information_gaps: Sequence[str],
) -> RecommendationResult:
    unique: dict[str, OptionEvaluation] = {}
    for evaluation in evaluations:
        if evaluation.verdict is not OptionVerdict.FEASIBLE:
            continue
        key = str(evaluation.option.option_id)
        unique.setdefault(key, evaluation)
    feasible = list(unique.values())
    scored = score_feasible_options(plan, feasible, preferences=preferences)
    entries = [_Entry(scored=item) for item in scored]
    front = _pareto_front(entries)
    profile = preferences.profile
    ordered_front = sorted(front, key=lambda item: _profile_order_key(item, profile))
    primary = ordered_front[0]
    cheapest = sorted(entries, key=_cheapest_key)[0]
    fastest = sorted(entries, key=_fastest_key)[0]

    def primary_message(entry: _Entry) -> str:
        label = PROFILE_LABELS[profile]
        price = entry.evaluation.total_price_fen or 0
        minutes = entry.evaluation.total_travel_minutes or 0
        return (
            f"{label}推荐：在 {len(entries)} 个可行方案中位于 Pareto 非支配集，"
            f"{label}得分 {float(_score_value(entry, profile)):.2f} / 100；"
            f"合计 {_format_yuan(price)} 元，全程 {minutes} 分钟（含换乘等待）。"
        )

    def cheapest_message(entry: _Entry, same_as_primary: bool) -> str:
        price = entry.evaluation.total_price_fen or 0
        primary_price = primary.evaluation.total_price_fen or 0
        minutes = entry.evaluation.total_travel_minutes or 0
        primary_minutes = primary.evaluation.total_travel_minutes or 0
        price_relation = (
            f"比首选便宜 {_format_yuan(primary_price - price)} 元"
            if price < primary_price
            else f"比首选贵 {_format_yuan(price - primary_price)} 元"
            if price > primary_price
            else "与首选同价"
        )
        duration_relation = (
            f"多花 {minutes - primary_minutes} 分钟"
            if minutes > primary_minutes
            else f"少花 {primary_minutes - minutes} 分钟"
            if minutes < primary_minutes
            else "耗时相同"
        )
        if same_as_primary:
            return (
                f"最低价：同时为全部 {len(entries)} 个可行方案中的实际最低价，"
                f"合计 {_format_yuan(price)} 元。"
            )
        return (
            f"最低价：全部可行方案中的实际最低价，合计 {_format_yuan(price)} 元；"
            f"{price_relation}，{duration_relation}。"
        )

    def fastest_message(entry: _Entry, same_as_primary: bool) -> str:
        minutes = entry.evaluation.total_travel_minutes or 0
        primary_minutes = primary.evaluation.total_travel_minutes or 0
        price = entry.evaluation.total_price_fen or 0
        primary_price = primary.evaluation.total_price_fen or 0
        duration_relation = (
            f"比首选少 {primary_minutes - minutes} 分钟"
            if minutes < primary_minutes
            else f"比首选多 {minutes - primary_minutes} 分钟"
            if minutes > primary_minutes
            else "与首选耗时相同"
        )
        price_relation = (
            f"多付 {_format_yuan(price - primary_price)} 元"
            if price > primary_price
            else f"少付 {_format_yuan(primary_price - price)} 元"
            if price < primary_price
            else "同价"
        )
        if same_as_primary:
            return (
                f"最快：同时为全部 {len(entries)} 个可行方案中的实际最短耗时，"
                f"全程 {minutes} 分钟（含换乘等待）。"
            )
        return (
            f"最快：全部可行方案中的实际最短耗时，全程 {minutes} 分钟；"
            f"{duration_relation}，{price_relation}。"
        )

    rows: list[_Entry] = []

    def add_winner(
        entry: _Entry,
        tag: RecommendationTag,
        reason: RecommendationReason,
    ) -> None:
        _add_tag(entry, tag, reason)
        if entry not in rows:
            rows.append(entry)

    add_winner(
        primary,
        PROFILE_TAGS[profile],
        RecommendationReason(code="PRIMARY_PROFILE", message=primary_message(primary)),
    )
    add_winner(
        cheapest,
        RecommendationTag.CHEAPEST,
        RecommendationReason(
            code="CHEAPEST",
            message=cheapest_message(cheapest, cheapest is primary),
        ),
    )
    add_winner(
        fastest,
        RecommendationTag.FASTEST,
        RecommendationReason(
            code="FASTEST",
            message=fastest_message(fastest, fastest is primary),
        ),
    )
    for entry in ordered_front:
        if len(rows) >= 3:
            break
        if entry in rows:
            continue
        difference_price = (
            (entry.evaluation.total_price_fen or 0)
            - (primary.evaluation.total_price_fen or 0)
        )
        difference_duration = (
            (entry.evaluation.total_travel_minutes or 0)
            - (primary.evaluation.total_travel_minutes or 0)
        )
        price_text = (
            f"便宜 {_format_yuan(-difference_price)} 元"
            if difference_price < 0
            else f"贵 {_format_yuan(difference_price)} 元"
        )
        saved_minutes = -difference_duration
        duration_text = (
            f"少 {saved_minutes} 分钟"
            if difference_duration < 0
            else f"多 {difference_duration} 分钟"
        )
        _add_tag(
            entry,
            RecommendationTag.ALTERNATIVE,
            RecommendationReason(
                code="ALTERNATIVE",
                message=(
                    f"备选方案：位于 Pareto 非支配集，"
                    f"{PROFILE_LABELS[profile]}得分 "
                    f"{float(_score_value(entry, profile)):.2f} / 100；"
                    f"比首选{price_text}、耗时{duration_text}。"
                ),
            ),
        )
        rows.append(entry)

    primary_price = primary.evaluation.total_price_fen or 0
    primary_duration = primary.evaluation.total_travel_minutes or 0
    recommended: list[RecommendedOption] = []
    for entry in rows:
        price = entry.evaluation.total_price_fen or 0
        duration = entry.evaluation.total_travel_minutes or 0
        recommended.append(
            RecommendedOption(
                option_id=entry.evaluation.option.option_id,
                evaluation=entry.evaluation,
                tags=list(entry.tags),
                score_breakdowns=entry.scored.breakdowns,
                comprehensive_score=round(
                    float(_score_value(entry, PreferenceProfile.COMPREHENSIVE)), 4
                ),
                profile_score=round(float(_score_value(entry, profile)), 4),
                price_difference_fen=price - primary_price,
                duration_difference_minutes=duration - primary_duration,
                reasons=list(entry.reasons),
                conditions=list(
                    conditions_for(plan, entry.evaluation, preferences)
                ),
            )
        )

    profile_best: list[ProfileBest] = []
    for candidate_profile in PreferenceProfile:
        ordered = sorted(
            front, key=lambda item: _profile_order_key(item, candidate_profile)
        )
        best = ordered[0]
        profile_best.append(
            ProfileBest(
                profile=candidate_profile,
                option_id=best.evaluation.option.option_id,
                total_score=round(
                    float(_score_value(best, candidate_profile)), 4
                ),
            )
        )
    pareto_in_order = sorted(
        front, key=lambda item: _profile_order_key(item, profile)
    )
    gaps = _collect_information_gaps(evaluations, information_gaps)
    return RecommendationResult(
        plan_id=plan.id,
        plan_revision=plan.revision,
        profile=profile,
        status=RecommendationStatus.RECOMMENDED,
        feasible_count=len(entries),
        pareto_option_ids=[
            item.evaluation.option.option_id for item in pareto_in_order
        ],
        profile_best=profile_best,
        recommended=recommended,
        relaxation=None,
        information_gaps=gaps,
        notes=list(RECOMMENDATION_NOTES),
        disclaimer=DISCLAIMER,
    )


def recommend_trip_plan(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    *,
    preferences: RecommendationPreferences | None = None,
    options_by_segment: Mapping[int, list[list[PlanLeg]]] | None = None,
    policy: StationTransferPolicy | None = None,
    information_gaps: Sequence[str] = (),
) -> RecommendationResult:
    resolved = preferences or RecommendationPreferences()
    feasible = [
        item for item in evaluations if item.verdict is OptionVerdict.FEASIBLE
    ]
    if feasible:
        return _build_feasible_result(
            plan, evaluations, resolved, information_gaps
        )
    gaps = _collect_information_gaps(evaluations, information_gaps)
    has_candidate_tree = _has_candidate_tree(plan, options_by_segment)
    insufficient = bool(gaps) or any(
        item.verdict is OptionVerdict.UNVERIFIED for item in evaluations
    )
    if not has_candidate_tree and not evaluations:
        insufficient = True
        message = "信息不足：已查范围内缺少可核验候选或查询覆盖不足，待核实。"
        if message not in gaps:
            gaps.append(message)
    if not gaps:
        gaps.append("信息不足：存在待核实项，暂无法确认结论。")
    notes = list(RECOMMENDATION_NOTES)
    relaxation = None
    if insufficient:
        status = RecommendationStatus.INSUFFICIENT_INFORMATION
        notes.append(
            "存在待核实、未知或覆盖不足信息，不给出确定不可行结论；"
            "请补全条件或核实数据后重试。"
        )
    else:
        status = RecommendationStatus.NO_SOLUTION
        relaxation = build_relaxation_explanation(
            plan,
            evaluations,
            options_by_segment=options_by_segment,
            policy=policy,
        )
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
        information_gaps=gaps if insufficient else [],
        notes=notes,
        disclaimer=DISCLAIMER,
    )


__all__ = [
    "DISCLAIMER",
    "PROFILE_WEIGHTS",
    "RECOMMENDATION_NOTES",
    "recommend_trip_plan",
]
