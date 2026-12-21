"""票务领域服务门面：报价准备、确认执行、订单查询与待办状态辅助。"""

from __future__ import annotations

from app.ticketing.booking_confirm import confirm_booking, lookup_confirmation
from app.ticketing.booking_prepare import prepare_booking
from app.ticketing.common import (
    QUOTE_TTL,
    PendingSnapshot,
    load_pending_snapshot,
    mark_pending_terminal,
    pending_snapshot,
    validate_replacement_ticket,
)
from app.ticketing.orders import (
    compute_order_status,
    get_order_details,
    list_order_events,
    list_orders,
    local_order_date,
)

__all__ = [
    "PendingSnapshot",
    "QUOTE_TTL",
    "compute_order_status",
    "confirm_booking",
    "get_order_details",
    "list_order_events",
    "list_orders",
    "load_pending_snapshot",
    "local_order_date",
    "lookup_confirmation",
    "mark_pending_terminal",
    "pending_snapshot",
    "prepare_booking",
    "validate_replacement_ticket",
]
