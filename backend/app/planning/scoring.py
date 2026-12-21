from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from app.planning.enums import (
    PreferenceProfile,
    RecommendationTag,
    ScoreDimension,
)
from app.planning.schemas import (
    DimensionScore,
    NormalizationRange,
    OptionEvaluation,
    RecommendationPreferences,
    ScoreBreakdown,
)
from app.planning.score_evidence import (
    conditions_for,
    time_match_detail,
    train_seat_detail,
)
from app.trips.schemas import TripPlan

PROFILE_WEIGHTS: dict[PreferenceProfile, dict[ScoreDimension, int]] = {
    PreferenceProfile.COMPREHENSIVE: {
        ScoreDimension.PRICE: 35,
        ScoreDimension.DURATION: 30,
        ScoreDimension.TIME_MATCH: 15,
        ScoreDimension.TRANSFER_CONVENIENCE: 15,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    },
    PreferenceProfile.ECONOMY: {
        ScoreDimension.PRICE: 60,
        ScoreDimension.DURATION: 15,
        ScoreDimension.TIME_MATCH: 10,
        ScoreDimension.TRANSFER_CONVENIENCE: 10,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    },
    PreferenceProfile.TIME: {
        ScoreDimension.PRICE: 15,
        ScoreDimension.DURATION: 55,
        ScoreDimension.TIME_MATCH: 15,
        ScoreDimension.TRANSFER_CONVENIENCE: 10,
        ScoreDimension.TRAIN_SEAT_MATCH: 5,
    },
    PreferenceProfile.COMFORT: {
        ScoreDimension.PRICE: 20,
        ScoreDimension.DURATION: 20,
        ScoreDimension.TIME_MATCH: 20,
        ScoreDimension.TRANSFER_CONVENIENCE: 25,
        ScoreDimension.TRAIN_SEAT_MATCH: 15,
    },
}

PROFILE_LABELS: dict[PreferenceProfile, str] = {
    PreferenceProfile.COMPREHENSIVE: "综合",
    PreferenceProfile.ECONOMY: "经济",
    PreferenceProfile.TIME: "时间",
    PreferenceProfile.COMFORT: "舒适",
}

PROFILE_TAGS: dict[PreferenceProfile, RecommendationTag] = {
    PreferenceProfile.COMPREHENSIVE: RecommendationTag.COMPREHENSIVE,
    PreferenceProfile.ECONOMY: RecommendationTag.ECONOMY,
    PreferenceProfile.TIME: RecommendationTag.TIME,
    PreferenceProfile.COMFORT: RecommendationTag.COMFORT,
}

_DIMENSION_FORMULAS: dict[ScoreDimension, str] = {
    ScoreDimension.PRICE: "(最大值 - 当前值) / (最大值 - 最小值)",
    ScoreDimension.DURATION: "(最大值 - 当前值) / (最大值 - 最小值)",
    ScoreDimension.TIME_MATCH: "已表达时间条件匹配数 / 已表达时间条件总数（缺失不扣分）",
    ScoreDimension.TRANSFER_CONVENIENCE: "1 / (1 + 换乘次数)",
    ScoreDimension.TRAIN_SEAT_MATCH: "软偏好匹配区间数 / 总区间数（缺失不扣分）",
}


@dataclass(frozen=True)
class ScoredEvaluation:
    evaluation: OptionEvaluation
    utilities: dict[ScoreDimension, Fraction]
    scores: dict[PreferenceProfile, Fraction]
    breakdowns: list[ScoreBreakdown]


def _reverse_utility(value: int, *, minimum: int, maximum: int) -> Fraction:
    if maximum == minimum:
        return Fraction(1)
    return Fraction(maximum - value, maximum - minimum)


def score_feasible_options(
    plan: TripPlan,
    evaluations: Sequence[OptionEvaluation],
    *,
    preferences: RecommendationPreferences | None = None,
) -> list[ScoredEvaluation]:
    resolved = preferences or RecommendationPreferences()
    if not evaluations:
        return []
    prices = [
        item.total_price_fen if item.total_price_fen is not None else 0
        for item in evaluations
    ]
    durations = [
        item.total_travel_minutes if item.total_travel_minutes is not None else 0
        for item in evaluations
    ]
    price_min, price_max = min(prices), max(prices)
    duration_min, duration_max = min(durations), max(durations)
    price_constant = price_min == price_max
    duration_constant = duration_min == duration_max
    normalization_ranges = [
        NormalizationRange(
            dimension=ScoreDimension.PRICE,
            min_value=price_min,
            max_value=price_max,
            constant=price_constant,
            formula="(最大值 - 当前值) / (最大值 - 最小值)；常量同分不除零",
        ),
        NormalizationRange(
            dimension=ScoreDimension.DURATION,
            min_value=duration_min,
            max_value=duration_max,
            constant=duration_constant,
            formula="(最大值 - 当前值) / (最大值 - 最小值)；常量同分不除零；总耗时含换乘等待",
        ),
    ]
    scored: list[ScoredEvaluation] = []
    for evaluation in evaluations:
        price = evaluation.total_price_fen if evaluation.total_price_fen is not None else 0
        duration = (
            evaluation.total_travel_minutes
            if evaluation.total_travel_minutes is not None
            else 0
        )
        price_u = _reverse_utility(price, minimum=price_min, maximum=price_max)
        duration_u = _reverse_utility(duration, minimum=duration_min, maximum=duration_max)
        time_u, time_explanation, time_evidence, _time_conditions = time_match_detail(
            plan, evaluation, resolved
        )
        transfer_count = evaluation.transfer_count
        transfer_u = Fraction(1, 1 + transfer_count)
        train_u, train_explanation, train_evidence, _soft = train_seat_detail(
            evaluation, resolved
        )
        utilities = {
            ScoreDimension.PRICE: price_u,
            ScoreDimension.DURATION: duration_u,
            ScoreDimension.TIME_MATCH: time_u,
            ScoreDimension.TRANSFER_CONVENIENCE: transfer_u,
            ScoreDimension.TRAIN_SEAT_MATCH: train_u,
        }
        trains = [
            leg.service_snapshot.train_number
            for segment in evaluation.option.segments
            for leg in segment.legs
        ]
        explanations = {
            ScoreDimension.PRICE: (
                f"{price} 分在可行集 [{price_min}, {price_max}] 中反向归一化"
                + ("；常量同分" if price_constant else "")
            ),
            ScoreDimension.DURATION: (
                f"{duration} 分钟（含换乘等待）在可行集 "
                f"[{duration_min}, {duration_max}] 中反向归一化"
                + ("；常量同分" if duration_constant else "")
            ),
            ScoreDimension.TIME_MATCH: time_explanation,
            ScoreDimension.TRANSFER_CONVENIENCE: (
                f"换乘次数 {transfer_count}，便利度 1/(1+{transfer_count})={float(transfer_u):.4f}"
            ),
            ScoreDimension.TRAIN_SEAT_MATCH: train_explanation,
        }
        evidence_by_dimension = {
            ScoreDimension.PRICE: [f"实际合计 {price} 分", "车次 " + ",".join(trains)],
            ScoreDimension.DURATION: [f"实际总耗时 {duration} 分钟", "车次 " + ",".join(trains)],
            ScoreDimension.TIME_MATCH: time_evidence,
            ScoreDimension.TRANSFER_CONVENIENCE: [f"换乘次数 {transfer_count}"],
            ScoreDimension.TRAIN_SEAT_MATCH: train_evidence,
        }
        scores: dict[PreferenceProfile, Fraction] = {}
        breakdowns: list[ScoreBreakdown] = []
        for profile in PreferenceProfile:
            weights = PROFILE_WEIGHTS[profile]
            dimensions: list[DimensionScore] = []
            total_fraction = Fraction(0)
            for dimension in ScoreDimension:
                utility = utilities[dimension]
                weight = weights[dimension]
                total_fraction += weight * utility
                dimensions.append(
                    DimensionScore(
                        dimension=dimension,
                        utility=round(float(utility), 6),
                        weight_percent=weight,
                        weighted_points=round(float(weight * utility), 4),
                        formula=_DIMENSION_FORMULAS[dimension],
                        explanation=explanations[dimension],
                        evidence=evidence_by_dimension[dimension],
                    )
                )
            scores[profile] = total_fraction
            breakdowns.append(
                ScoreBreakdown(
                    profile=profile,
                    dimensions=dimensions,
                    total_score=round(float(total_fraction), 4),
                    normalization_ranges=normalization_ranges,
                )
            )
        scored.append(
            ScoredEvaluation(
                evaluation=evaluation,
                utilities=utilities,
                scores=scores,
                breakdowns=breakdowns,
            )
        )
    return scored


__all__ = [
    "PROFILE_LABELS",
    "PROFILE_TAGS",
    "PROFILE_WEIGHTS",
    "ScoredEvaluation",
    "conditions_for",
    "score_feasible_options",
]
