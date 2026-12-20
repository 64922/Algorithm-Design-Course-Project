from __future__ import annotations

from app.planning.enums import IssueCode
from app.planning.schemas import ConstraintIssue


def make_issue(
    code: IssueCode,
    message: str,
    *,
    segment_position: int | None = None,
    leg_position: int | None = None,
) -> ConstraintIssue:
    return ConstraintIssue(
        code=code,
        message=message,
        segment_position=segment_position,
        leg_position=leg_position,
    )


__all__ = ["make_issue"]
