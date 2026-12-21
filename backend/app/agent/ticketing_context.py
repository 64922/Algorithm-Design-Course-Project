"""订单引用作用域加载：为确定性规划与图校验提供只读订单 ID 映射。"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database.session import Database
from app.ticketing.models import Order

logger = logging.getLogger("railmind")


def load_order_scope(
    database: Database,
) -> tuple[frozenset[uuid.UUID], dict[str, uuid.UUID]]:
    try:
        with database.session() as session:
            rows = list(session.execute(select(Order.id, Order.order_number)).all())
    except SQLAlchemyError as error:
        logger.warning("读取订单引用作用域失败 error=%s", type(error).__name__)
        return frozenset(), {}
    ids: set[uuid.UUID] = set()
    references: dict[str, uuid.UUID] = {}
    for order_id, order_number in rows:
        ids.add(order_id)
        references[str(order_id)] = order_id
        if isinstance(order_number, str) and order_number.strip():
            references[order_number.strip().upper()] = order_id
    return frozenset(ids), references


__all__ = ["load_order_scope"]
