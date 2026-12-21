"""费用试算领域用例：退票只读试算；改签未交付不返回确定金额。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.ticketing.errors import TicketingError
from app.ticketing.refund_evaluation import estimate_refund
from app.ticketing.refund_schemas import EstimateFeeData, EstimateFeeInput


def estimate_fee(
    session: Session,
    request: EstimateFeeInput,
    *,
    now: datetime,
) -> EstimateFeeData:
    if request.action != "REFUND":
        raise TicketingError(
            "TOOL_NOT_AVAILABLE",
            "改签费用试算尚未交付，未查询或修改任何数据，不报确定金额",
            retryable=False,
        )
    return estimate_refund(
        session,
        order_id=request.order_id,
        ticket_ids=list(request.ticket_ids),
        now=now,
    )


def estimate_refund_by_ids(
    session: Session,
    *,
    order_id: uuid.UUID,
    ticket_ids: list[uuid.UUID],
    now: datetime,
) -> EstimateFeeData:
    return estimate_refund(session, order_id=order_id, ticket_ids=ticket_ids, now=now)


__all__ = ["estimate_fee", "estimate_refund_by_ids"]
