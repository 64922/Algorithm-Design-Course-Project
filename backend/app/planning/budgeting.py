from __future__ import annotations

from app.planning.enums import IssueCode
from app.planning.issues import make_issue
from app.planning.schemas import (
    BudgetAssessment,
    ConstraintIssue,
    PassengerCost,
    SegmentCost,
)
from app.trips.enums import BudgetMode, BudgetScope
from app.trips.schemas import BudgetSpec


def _issue(
    code: IssueCode,
    message: str,
    *,
    segment_position: int | None = None,
    leg_position: int | None = None,
) -> ConstraintIssue:
    return make_issue(
        code,
        message,
        segment_position=segment_position,
        leg_position=leg_position,
    )


def _assess_single(
    budget: BudgetSpec,
    target: str,
    actual_fen: int | None,
    *,
    segment_position: int | None,
) -> tuple[BudgetAssessment, ConstraintIssue | None]:
    is_hard = budget.mode is BudgetMode.HARD
    if actual_fen is None:
        within: bool | None = None
        excluded = False
        if is_hard:
            message = (
                f"{target}费用未知，硬预算无法核对（不用于排除，标记待核实）"
            )
        else:
            message = f"{target}费用未知，偏好预算无法核对（偏好预算不用于排除）"
    else:
        within = actual_fen <= budget.amount_fen
        excluded = is_hard and not within
        if within:
            if actual_fen == budget.amount_fen:
                message = (
                    f"{target} {actual_fen} 分恰好等于预算上限 "
                    f"{budget.amount_fen} 分，保留"
                )
            else:
                label = "硬预算上限" if is_hard else "偏好预算"
                message = f"{target} {actual_fen} 分在{label} {budget.amount_fen} 分内"
        elif is_hard:
            message = (
                f"{target} {actual_fen} 分超过硬预算上限 {budget.amount_fen} 分，"
                "严格超限排除"
            )
        else:
            message = (
                f"{target} {actual_fen} 分超出偏好预算 {budget.amount_fen} 分"
                "（偏好预算仅提示，不排除）"
            )
    assessment = BudgetAssessment(
        budget=budget,
        segment_position=segment_position,
        actual_fen=actual_fen,
        within=within,
        excluded=excluded,
        message=message,
    )
    issue = (
        _issue(
            IssueCode.HARD_BUDGET_EXCEEDED,
            message,
            segment_position=segment_position,
        )
        if excluded
        else None
    )
    return assessment, issue


def evaluate_budgets(
    budgets: list[BudgetSpec],
    segment_costs: list[SegmentCost],
    passenger_costs: list[PassengerCost],
    total_price_fen: int | None,
    per_passenger_total_fen: int | None,
) -> tuple[list[BudgetAssessment], list[ConstraintIssue]]:
    assessments: list[BudgetAssessment] = []
    issues: list[ConstraintIssue] = []
    segment_by_position = {cost.segment_position: cost for cost in segment_costs}
    for budget in budgets:
        if budget.scope is BudgetScope.TRIP_TOTAL:
            assessment, issue = _assess_single(
                budget, "全程合计", total_price_fen, segment_position=None
            )
            assessments.append(assessment)
            if issue is not None:
                issues.append(issue)
        elif budget.scope is BudgetScope.TRIP_PER_PERSON:
            if any(cost.total_fen is None for cost in passenger_costs):
                actual: int | None = None
            else:
                actual = max(
                    (cost.total_fen for cost in passenger_costs if cost.total_fen is not None),
                    default=per_passenger_total_fen or 0,
                )
            assessment, issue = _assess_single(
                budget, "全程每人", actual, segment_position=None
            )
            assessments.append(assessment)
            if issue is not None:
                issues.append(issue)
        else:
            if budget.segment_position is not None:
                positions = [budget.segment_position]
            else:
                positions = [cost.segment_position for cost in segment_costs]
            for position in positions:
                if position not in segment_by_position:
                    raise ValueError(f"预算指定的行程段 {position} 不存在")
                cost = segment_by_position[position]
                if budget.scope is BudgetScope.SEGMENT_TOTAL:
                    target = f"行程段 {position} 合计"
                    actual_segment = cost.total_fen
                else:
                    target = f"行程段 {position} 每人"
                    actual_segment = cost.per_person_fen
                assessment, issue = _assess_single(
                    budget,
                    target,
                    actual_segment,
                    segment_position=position,
                )
                assessments.append(assessment)
                if issue is not None:
                    issues.append(issue)
    return assessments, issues


__all__ = ["evaluate_budgets"]
