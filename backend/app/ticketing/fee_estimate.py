"""费用试算领域用例：退票与改签只读试算；改签须指定替代对象。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.ticketing.change_evaluation import estimate_change
from app.ticketing.refund_evaluation import estimate_refund
from app.ticketing.refund_schemas import EstimateFeeData, EstimateFeeInput


def estimate_fee(
    session: Session,
    request: EstimateFeeInput,
    *,
    now: datetime,
) -> EstimateFeeData:
    if request.action == "CHANGE":
        return estimate_change(
            session,
            order_id=request.order_id,
            ticket_ids=list(request.ticket_ids),
            replacement_id=request.replacement_id,
            replacement_seat_type=request.replacement_seat_type,
            replacements=request.replacements,
            now=now,
        )
    return estimate_refund(
        session,
        order_id=request.order_id,
        ticket_ids=list(request.ticket_ids),
        now=now,
    )


__all__ = ["estimate_fee"]
