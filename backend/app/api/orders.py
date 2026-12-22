"""订单只读 REST：列表、详情、操作历史、退票/改签只读试算与改签候选车次。"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError

from app.api.trip_support import clock_of, database_of, json_error
from app.ticketing import service as ticketing_service
from app.ticketing.change_schemas import (
    ChangeCandidateListData,
    TicketReplacement,
)
from app.ticketing.errors import (
    OrderDataError,
    OrderNotFoundError,
    QuoteConditionError,
    TicketValidationError,
)
from app.ticketing.refund_schemas import EstimateFeeData, EstimateFeeInput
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


class RefundEstimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_ticket_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value


class ChangeEstimateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    replacements: list[TicketReplacement] = Field(min_length=1)

    @field_validator("ticket_ids")
    @classmethod
    def _unique_ticket_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("目标票不能重复")
        return value

    @model_validator(mode="after")
    def _match_replacements(self) -> ChangeEstimateRequest:
        replaced = [item.ticket_id for item in self.replacements]
        if (
            len(set(replaced)) != len(replaced)
            or set(replaced) != set(self.ticket_ids)
            or len(replaced) != len(self.ticket_ids)
        ):
            raise ValueError("逐票替换对象必须与目标票集一一对应")
        return self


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


@router.post(
    "/orders/{order_id}/refund-estimate",
    response_model=EstimateFeeData,
    summary="退票费用只读试算（不写待办、票据或库存）",
)
def estimate_refund(
    request: Request, order_id: uuid.UUID, payload: RefundEstimateRequest
) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            data = ticketing_service.estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=order_id,
                    ticket_ids=payload.ticket_ids,
                    action="REFUND",
                ),
                now=clock_of(request)(),
            )
    except OrderNotFoundError as error:
        return json_error(
            request, 404, "ORDER_NOT_FOUND", error.message, retryable=False
        )
    except TicketValidationError as error:
        return json_error(
            request, 422, error.code, error.message, retryable=False
        )
    except OrderDataError as error:
        return json_error(request, 422, "ORDER_INVALID", error.message, retryable=False)
    except QuoteConditionError as error:
        return json_error(
            request, 409, error.code, error.message, retryable=error.retryable
        )
    except SQLAlchemyError:
        return json_error(
            request,
            503,
            "DATA_SOURCE_UNAVAILABLE",
            "本地订单数据暂不可用，请稍后重试",
            retryable=True,
        )
    return data


@router.post(
    "/orders/{order_id}/change-estimate",
    response_model=EstimateFeeData,
    summary="改签费用只读试算（不写待办、票据或库存）",
)
def estimate_change(
    request: Request, order_id: uuid.UUID, payload: ChangeEstimateRequest
) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            data = ticketing_service.estimate_fee(
                session,
                EstimateFeeInput(
                    order_id=order_id,
                    ticket_ids=payload.ticket_ids,
                    action="CHANGE",
                    replacements=payload.replacements,
                ),
                now=clock_of(request)(),
            )
    except OrderNotFoundError as error:
        return json_error(
            request, 404, "ORDER_NOT_FOUND", error.message, retryable=False
        )
    except TicketValidationError as error:
        return json_error(
            request, 422, error.code, error.message, retryable=False
        )
    except OrderDataError as error:
        return json_error(request, 422, "ORDER_INVALID", error.message, retryable=False)
    except QuoteConditionError as error:
        return json_error(
            request, 409, error.code, error.message, retryable=error.retryable
        )
    except SQLAlchemyError:
        return json_error(
            request,
            503,
            "DATA_SOURCE_UNAVAILABLE",
            "本地订单数据暂不可用，请稍后重试",
            retryable=True,
        )
    return data


@router.get(
    "/orders/{order_id}/change-candidates",
    response_model=ChangeCandidateListData,
    summary="列出指定票据可改签的本地模拟替代车次与席别（只读）",
)
def get_change_candidates(
    request: Request,
    order_id: uuid.UUID,
    ticket_id: Annotated[uuid.UUID, Query()],
) -> object:
    database = database_of(request)
    try:
        with database.session() as session:
            data = ticketing_service.list_change_candidates(
                session,
                order_id=order_id,
                ticket_id=ticket_id,
                now=clock_of(request)(),
            )
    except OrderNotFoundError as error:
        return json_error(
            request, 404, "ORDER_NOT_FOUND", error.message, retryable=False
        )
    except TicketValidationError as error:
        return json_error(
            request, 422, error.code, error.message, retryable=False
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
    return data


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
