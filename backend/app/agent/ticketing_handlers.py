"""票务工具 handler：prepare_booking、list_orders、get_order_details。

不新增任何直接提交交易/出票工具；确认执行仅由后端确认处理器完成。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent.tool_schemas import (
    GetOrderDetailsInput,
    GetOrderDetailsOutput,
    ListOrdersInput,
    ListOrdersOutput,
    PrepareBookingInput,
    PrepareBookingOutput,
)
from app.conversation.models import ConversationState
from app.core.time import to_utc, utc_now
from app.planning.result_sets import combine_result_sets, result_set_collection
from app.ticketing import service as ticketing_service
from app.ticketing.errors import (
    BookingNotFoundError,
    BookingRevisionConflict,
    InvalidPassengerError,
    OrderDataError,
    QuoteConditionError,
    ResultSetError,
    TicketValidationError,
)
from app.tool_contract import ToolStatus, error_result
from app.trips import service as trips_service
from app.trips.errors import TripNotFound, TripValidationError

if TYPE_CHECKING:
    from app.agent.tool_registry import AgentContext, ToolHandler


def _load_db_result_sets(database: Any, conversation_id: uuid.UUID) -> Any:
    with database.session() as session:
        row = session.scalar(
            select(ConversationState).where(
                ConversationState.conversation_id == conversation_id
            )
        )
        if row is None:
            return ()
        focus = dict(row.focus or {})
        return result_set_collection(focus.get("planning_result_sets"))


def build_ticketing_handlers(
    database: Any,
    clock: Callable[[], Any],
) -> dict[str, ToolHandler]:
    def now_value() -> datetime:
        value = clock()
        return to_utc(value) if isinstance(value, datetime) else utc_now()

    def cancelled(context: AgentContext) -> bool:
        event = context.cancel_event
        if event is not None and event.is_set():
            return True
        return bool(context.cancel_check is not None and context.cancel_check())

    def invalid_output(output_model: type[BaseModel], message: str) -> BaseModel:
        return error_result(
            output_model, ToolStatus.FAILED, "INVALID_PARAMS", message, False
        )

    def not_found_output(output_model: type[BaseModel]) -> BaseModel:
        return output_model.model_validate(
            {
                "status": ToolStatus.NO_RESULT,
                "data": None,
                "error": None,
                "missing_fields": [],
                "degraded": False,
            }
        )

    def unavailable_output(output_model: type[BaseModel]) -> BaseModel:
        return error_result(
            output_model,
            ToolStatus.UNAVAILABLE,
            "DATA_SOURCE_UNAVAILABLE",
            "本地票务数据暂不可用，请稍后重试",
            True,
        )

    def latest_revision(trip_id: uuid.UUID) -> int | None:
        try:
            with database.session() as session:
                return trips_service.get_trip(session, trip_id).revision
        except TripNotFound:
            return None
        except (TripValidationError, SQLAlchemyError):
            return None

    def prepare_booking_handler(payload: Any, context: AgentContext) -> BaseModel:
        try:
            request = PrepareBookingInput.model_validate(payload)
        except ValidationError:
            return invalid_output(PrepareBookingOutput, "购票报价参数不合法，请检查后重试")
        if request.trip_id not in context.allowed_trip_ids:
            return error_result(
                PrepareBookingOutput,
                ToolStatus.CONFLICT,
                "UNAUTHORIZED_OBJECT",
                "目标计划不属于当前会话或执行上下文",
                False,
            )
        if context.trip_revisions.get(request.trip_id) != request.revision:
            latest = latest_revision(request.trip_id)
            if latest is None:
                return not_found_output(PrepareBookingOutput)
            return error_result(
                PrepareBookingOutput,
                ToolStatus.CONFLICT,
                "REVISION_CONFLICT",
                f"行程计划版本冲突：期望版本 {request.revision}，当前最新 revision 为 {latest}",
                True,
            )
        if cancelled(context):
            return error_result(
                PrepareBookingOutput,
                ToolStatus.FAILED,
                "TOOL_CANCELLED",
                "执行已停止，未保存报价",
                False,
            )
        planning_sets = combine_result_sets(context.planning_sets)
        try:
            planning_sets = combine_result_sets(
                planning_sets, _load_db_result_sets(database, context.conversation_id)
            )
        except SQLAlchemyError:
            return unavailable_output(PrepareBookingOutput)
        try:
            with database.session() as session:
                quote = ticketing_service.prepare_booking(
                    session,
                    request,
                    conversation_id=context.conversation_id,
                    planning_sets=planning_sets,
                    now=now_value(),
                )
        except BookingNotFoundError:
            return not_found_output(PrepareBookingOutput)
        except BookingRevisionConflict as error:
            return error_result(
                PrepareBookingOutput,
                ToolStatus.CONFLICT,
                error.code,
                error.message,
                error.retryable,
            )
        except (ResultSetError, QuoteConditionError) as error:
            return error_result(
                PrepareBookingOutput,
                ToolStatus.CONFLICT,
                error.code,
                error.message,
                error.retryable,
            )
        except InvalidPassengerError as error:
            return error_result(
                PrepareBookingOutput,
                ToolStatus.FAILED,
                error.code,
                error.message,
                False,
            )
        except TicketValidationError as error:
            return error_result(
                PrepareBookingOutput, ToolStatus.FAILED, error.code, error.message, False
            )
        except SQLAlchemyError:
            return unavailable_output(PrepareBookingOutput)
        return PrepareBookingOutput(
            status=ToolStatus.SUCCESS,
            data=quote,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def list_orders_handler(payload: Any, _context: AgentContext) -> BaseModel:
        try:
            request = ListOrdersInput.model_validate(payload)
        except ValidationError:
            return invalid_output(ListOrdersOutput, "订单查询参数不合法")
        try:
            with database.session() as session:
                items = ticketing_service.list_orders(
                    session,
                    query=request.query,
                    status=request.status,
                    departure_date=request.departure_date,
                )
        except TicketValidationError as error:
            return error_result(
                ListOrdersOutput, ToolStatus.FAILED, error.code, error.message, False
            )
        except OrderDataError as error:
            return error_result(
                ListOrdersOutput, ToolStatus.FAILED, error.code, error.message, False
            )
        except SQLAlchemyError:
            return unavailable_output(ListOrdersOutput)
        from app.ticketing.schemas import ListOrdersData

        return ListOrdersOutput(  # noqa: PLC0415
            status=ToolStatus.SUCCESS if items else ToolStatus.NO_RESULT,
            data=ListOrdersData(items=items),
            error=None,
            missing_fields=[],
            degraded=False,
        )

    def get_order_details_handler(payload: Any, _context: AgentContext) -> BaseModel:
        try:
            request = GetOrderDetailsInput.model_validate(payload)
        except ValidationError:
            return invalid_output(GetOrderDetailsOutput, "订单 ID 不合法")
        try:
            with database.session() as session:
                detail = ticketing_service.get_order_details(session, request.order_id)
        except OrderDataError as error:
            return error_result(
                GetOrderDetailsOutput, ToolStatus.FAILED, error.code, error.message, False
            )
        except SQLAlchemyError:
            return unavailable_output(GetOrderDetailsOutput)
        if detail is None:
            return not_found_output(GetOrderDetailsOutput)
        return GetOrderDetailsOutput(
            status=ToolStatus.SUCCESS,
            data=detail,
            error=None,
            missing_fields=[],
            degraded=False,
        )

    return {
        "prepare_booking": prepare_booking_handler,
        "list_orders": list_orders_handler,
        "get_order_details": get_order_details_handler,
    }


__all__ = ["build_ticketing_handlers"]
