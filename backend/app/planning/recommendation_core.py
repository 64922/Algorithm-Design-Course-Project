"""Pareto 推荐核心：评分排序、标签合并、文案与可行结果构建。"""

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
from app.railway.enums import SOURCE_LOCAL_SIMULATED, DataSource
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


def _disclaimer(source: DataSource) -> str:
    if source is SOURCE_LOCAL_SIMULATED:
        return DISCLAIMER
    return (
        f"结果仅基于当前已查候选范围与 {source.value} 在线查询数据，"
        "不代表实时余票或全网最优，不宣称全网最优。"
    )


def _notes(source: DataSource) -> list[str]:
    if source is SOURCE_LOCAL_SIMULATED:
        return list(RECOMMENDATION_NOTES)
    first = (
        f"推荐与得分仅基于当前已查候选范围与 {source.value} 在线查询数据，"
        "不宣称全网最优。"
    )
    return [first, *RECOMMENDATION_NOTES[1:]]


@dataclass
class ScoredEntry:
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


def score_value(entry: ScoredEntry, profile: PreferenceProfile) -> Fraction:
    return entry.scored.scores[profile]


def profile_order_key(
    entry: ScoredEntry, profile: PreferenceProfile
) -> tuple[Fraction, Fraction, OptionSignature, str]:
    return (
        -score_value(entry, profile),
        -score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def cheapest_key(
    entry: ScoredEntry,
) -> tuple[int, Fraction, OptionSignature, str]:
    price = entry.evaluation.total_price_fen
    return (
        price if price is not None else 10**18,
        -score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def fastest_key(
    entry: ScoredEntry,
) -> tuple[int, Fraction, OptionSignature, str]:
    duration = entry.evaluation.total_travel_minutes
    return (
        duration if duration is not None else 10**18,
        -score_value(entry, PreferenceProfile.COMPREHENSIVE),
        entry.signature,
        entry.option_id,
    )


def dominates(left: ScoredEntry, right: ScoredEntry) -> bool:
    left_u = left.scored.utilities
    right_u = right.scored.utilities
    return all(left_u[dim] >= right_u[dim] for dim in ScoreDimension) and any(
        left_u[dim] > right_u[dim] for dim in ScoreDimension
    )


def pareto_front(entries: list[ScoredEntry]) -> list[ScoredEntry]:
    return [
        entry
        for entry in entries
        if not any(
            other is not entry and dominates(other, entry) for other in entries
        )
    ]


def format_yuan(fen: int) -> str:
    return f"{fen / 100:.2f}"


def add_tag(
    entry: ScoredEntry, tag: RecommendationTag, reason: RecommendationReason
) -> None:
    if tag not in entry.tags:
        entry.tags.append(tag)
    if all(existing.code != reason.code for existing in entry.reasons):
        entry.reasons.append(reason)


def collect_information_gaps(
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


def has_candidate_tree(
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


def price_relation(
    value: int,
    baseline: int,
    *,
    lower_prefix: str,
    higher_prefix: str,
    same_text: str,
) -> str:
    if value < baseline:
        return f"{lower_prefix} {format_yuan(baseline - value)} 元"
    if value > baseline:
        return f"{higher_prefix} {format_yuan(value - baseline)} 元"
    return same_text


def duration_relation(
    value: int,
    baseline: int,
    *,
    shorter_prefix: str,
    longer_prefix: str,
    same_text: str,
) -> str:
    if value < baseline:
        return f"{shorter_prefix} {baseline - value} 分钟"
    if value > baseline:
        return f"{longer_prefix} {value - baseline} 分钟"
    return same_text


def primary_reason(
    entry: ScoredEntry,
    profile: PreferenceProfile,
    feasible_count: int,
) -> RecommendationReason:
    label = PROFILE_LABELS[profile]
    price = entry.evaluation.total_price_fen or 0
    minutes = entry.evaluation.total_travel_minutes or 0
    return RecommendationReason(
        code="PRIMARY_PROFILE",
        message=(
            f"{label}推荐：在 {feasible_count} 个可行方案中位于 Pareto 非支配集，"
            f"{label}得分 {float(score_value(entry, profile)):.2f} / 100；"
            f"合计 {format_yuan(price)} 元，全程 {minutes} 分钟（含换乘等待）。"
        ),
    )


def cheapest_reason(
    entry: ScoredEntry,
    primary: ScoredEntry,
    feasible_count: int,
) -> RecommendationReason:
    price = entry.evaluation.total_price_fen or 0
    primary_price = primary.evaluation.total_price_fen or 0
    minutes = entry.evaluation.total_travel_minutes or 0
    primary_minutes = primary.evaluation.total_travel_minutes or 0
    if entry is primary:
        message = (
            f"最低价：同时为全部 {feasible_count} 个可行方案中的实际最低价，"
            f"合计 {format_yuan(price)} 元。"
        )
    else:
        price_text = price_relation(
            price,
            primary_price,
            lower_prefix="比首选便宜",
            higher_prefix="比首选贵",
            same_text="与首选同价",
        )
        duration_text = duration_relation(
            minutes,
            primary_minutes,
            shorter_prefix="少花",
            longer_prefix="多花",
            same_text="耗时相同",
        )
        message = (
            f"最低价：全部可行方案中的实际最低价，合计 {format_yuan(price)} 元；"
            f"{price_text}，{duration_text}。"
        )
    return RecommendationReason(code="CHEAPEST", message=message)


def fastest_reason(
    entry: ScoredEntry,
    primary: ScoredEntry,
    feasible_count: int,
) -> RecommendationReason:
    minutes = entry.evaluation.total_travel_minutes or 0
    primary_minutes = primary.evaluation.total_travel_minutes or 0
    price = entry.evaluation.total_price_fen or 0
    primary_price = primary.evaluation.total_price_fen or 0
    if entry is primary:
        message = (
            f"最快：同时为全部 {feasible_count} 个可行方案中的实际最短耗时，"
            f"全程 {minutes} 分钟（含换乘等待）。"
        )
    else:
        duration_text = duration_relation(
            minutes,
            primary_minutes,
            shorter_prefix="比首选少",
            longer_prefix="比首选多",
            same_text="与首选耗时相同",
        )
        price_text = price_relation(
            price,
            primary_price,
            lower_prefix="少付",
            higher_prefix="多付",
            same_text="同价",
        )
        message = (
            f"最快：全部可行方案中的实际最短耗时，全程 {minutes} 分钟；"
            f"{duration_text}，{price_text}。"
        )
    return RecommendationReason(code="FASTEST", message=message)


def alternative_reason(
    entry: ScoredEntry,
    primary: ScoredEntry,
    profile: PreferenceProfile,
) -> RecommendationReason:
    price = entry.evaluation.total_price_fen or 0
    primary_price = primary.evaluation.total_price_fen or 0
    minutes = entry.evaluation.total_travel_minutes or 0
    primary_minutes = primary.evaluation.total_travel_minutes or 0
    price_text = price_relation(
        price,
        primary_price,
        lower_prefix="比首选便宜",
        higher_prefix="比首选贵",
        same_text="与首选同价",
    )
    duration_text = duration_relation(
        minutes,
        primary_minutes,
        shorter_prefix="耗时少",
        longer_prefix="耗时多",
        same_text="耗时相同",
    )
    return RecommendationReason(
        code="ALTERNATIVE",
        message=(
            f"备选方案：位于 Pareto 非支配集，"
            f"{PROFILE_LABELS[profile]}得分 "
            f"{float(score_value(entry, profile)):.2f} / 100；"
            f"{price_text}、{duration_text}。"
        ),
    )


def build_feasible_result(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    preferences: RecommendationPreferences,
    information_gaps: Sequence[str],
    *,
    source: DataSource = SOURCE_LOCAL_SIMULATED,
) -> RecommendationResult:
    unique: dict[str, OptionEvaluation] = {}
    for evaluation in evaluations:
        if evaluation.verdict is not OptionVerdict.FEASIBLE:
            continue
        key = str(evaluation.option.option_id)
        unique.setdefault(key, evaluation)
    feasible = list(unique.values())
    scored = score_feasible_options(plan, feasible, preferences=preferences)
    entries = [ScoredEntry(scored=item) for item in scored]
    front = pareto_front(entries)
    profile = preferences.profile
    ordered_front = sorted(front, key=lambda item: profile_order_key(item, profile))
    primary = ordered_front[0]
    cheapest = sorted(entries, key=cheapest_key)[0]
    fastest = sorted(entries, key=fastest_key)[0]

    add_tag(primary, PROFILE_TAGS[profile], primary_reason(primary, profile, len(entries)))
    add_tag(cheapest, RecommendationTag.CHEAPEST, cheapest_reason(cheapest, primary, len(entries)))
    add_tag(fastest, RecommendationTag.FASTEST, fastest_reason(fastest, primary, len(entries)))
    rows: list[ScoredEntry] = [primary]
    for entry in (cheapest, fastest):
        if entry not in rows:
            rows.append(entry)
    for entry in ordered_front:
        if len(rows) >= 3:
            break
        if entry in rows:
            continue
        add_tag(
            entry,
            RecommendationTag.ALTERNATIVE,
            alternative_reason(entry, primary, profile),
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
                    float(score_value(entry, PreferenceProfile.COMPREHENSIVE)), 4
                ),
                profile_score=round(float(score_value(entry, profile)), 4),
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
        best = sorted(
            front, key=lambda item: profile_order_key(item, candidate_profile)
        )[0]
        profile_best.append(
            ProfileBest(
                profile=candidate_profile,
                option_id=best.evaluation.option.option_id,
                total_score=round(float(score_value(best, candidate_profile)), 4),
            )
        )
    pareto_in_order = sorted(front, key=lambda item: profile_order_key(item, profile))
    gaps = collect_information_gaps(evaluations, information_gaps)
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
        notes=_notes(source),
        disclaimer=_disclaimer(source),
    )


__all__ = [
    "DISCLAIMER",
    "PROFILE_WEIGHTS",
    "RECOMMENDATION_NOTES",
    "ScoredEntry",
    "add_tag",
    "build_feasible_result",
    "cheapest_key",
    "collect_information_gaps",
    "dominates",
    "fastest_key",
    "format_yuan",
    "has_candidate_tree",
    "pareto_front",
    "profile_order_key",
    "score_value",
]
