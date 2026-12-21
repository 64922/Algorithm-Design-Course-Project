"""订单只读 REST：列表、详情与操作历史；不提供绕过对话的写接口。"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from app.api.trip_support import database_of, json_error
from app.ticketing import service as ticketing_service
from app.ticketing.errors import OrderDataError, TicketValidationError
from app.ticketing.schemas import (
    GetOrderDetailsData,
    OrderEventRecord,
    OrderStatus,
    OrderSummary,
)

router = APIRouter(tags=["orders"])


class OrderListResponse(BaseModel):
    items: list[OrderSummary]


class OrderEventsResponse(BaseModel):
    items: list[OrderEventRecord]


@router.get("/orders", response_model=OrderListResponse, summary="查询订单列表（只读）")
def list_orders(
    request: Request,
    q: Annotated[str | None, Query(max_length=200)] = None,
    status: Annotated[OrderStatus | None, Query()] = None,
    departure_date: Annotated[date | None, Query()] = None,
    trip_id: Annotated[uuid.UUID | None, Query()] = None,
) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            items = ticketing_service.list_orders(
                session,
                query=q,
                status=status,
                departure_date=departure_date,
                trip_id=trip_id,
            )
    except TicketValidationError as error:
        return json_error(
            request, 422, "VALIDATION_ERROR", error.message, retryable=False
        )
    except OrderDataError as error:
        return json_error(request, 422, "ORDER_INVALID", error.message, retryable=False)
    except SQLAlchemyError:
        return json_error(
            request,
            503,
            "DATA_SOURCE_UNAVAILABLE",
            "本地订单数据暂不可用，请稍后重试",
            retryable=True,
        )
    return OrderListResponse(items=items)


@router.get(
    "/orders/{order_id}",
    response_model=GetOrderDetailsData,
    summary="读取订单、票据快照与操作历史（只读）",
)
def get_order(request: Request, order_id: uuid.UUID) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            detail = ticketing_service.get_order_details(session, order_id)
    except OrderDataError as error:
        return json_error(request, 422, "ORDER_INVALID", error.message, retryable=False)
    except SQLAlchemyError:
        return json_error(
            request,
            503,
            "DATA_SOURCE_UNAVAILABLE",
            "本地订单数据暂不可用，请稍后重试",
            retryable=True,
        )
    if detail is None:
        raise HTTPException(status_code=404, detail="订单不存在或已被删除")
    return detail


@router.get(
    "/orders/{order_id}/events",
    response_model=OrderEventsResponse,
    summary="读取订单操作历史（只读）",
)
def get_order_events(request: Request, order_id: uuid.UUID) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            events = ticketing_service.list_order_events(session, order_id)
    except OrderDataError as error:
        return json_error(request, 422, "ORDER_INVALID", error.message, retryable=False)
    except SQLAlchemyError:
        return json_error(
            request,
            503,
            "DATA_SOURCE_UNAVAILABLE",
            "本地订单数据暂不可用，请稍后重试",
            retryable=True,
        )
    if events is None:
        raise HTTPException(status_code=404, detail="订单不存在或已被删除")
    return OrderEventsResponse(items=events)


__all__ = ["router"]
