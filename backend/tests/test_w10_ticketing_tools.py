from __future__ import annotations

import threading
import uuid

from sqlalchemy import select
from w10_ticketing_support import (
    NOW,
    build_ticketing_env,
    create_conversation,
    table_counts,
)

from app.agent.tool_registry import AgentContext, ToolMode, create_tool_registry
from app.core.config import Settings
from app.ticketing.models import PendingOperationRecord
from app.ticketing.schemas import (
    GetOrderDetailsInput,
    GetOrderDetailsOutput,
    ListOrdersInput,
    ListOrdersOutput,
    PrepareBookingInput,
    PrepareBookingOutput,
)
from app.ticketing.service import confirm_booking, get_order_details
from app.tool_contract import ToolStatus


def _context(
    env,
    conversation_id: uuid.UUID,
    *,
    allowed: bool = True,
    revision: int = 1,
    planning_sets: tuple | None = None,
    cancel_event: object | None = None,
) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=conversation_id,
        allowed_trip_ids=frozenset({env.plan.id}) if allowed else frozenset(),
        trip_revisions={env.plan.id: revision} if allowed else {},
        planning_sets=(env.result_set,) if planning_sets is None else planning_sets,
        cancel_event=cancel_event,
    )


def test_ticketing_tool_handlers_prepare_authorization_validation_and_cancel(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        assert len(registry.names()) == 22
        prepare_spec = registry.spec("prepare_booking")
        assert prepare_spec is not None and prepare_spec.available
        assert prepare_spec.handler is not None and prepare_spec.mode is ToolMode.WRITE
        for name in ("list_orders", "get_order_details", "estimate_fee"):
            spec = registry.spec(name)
            assert spec is not None and spec.available and spec.handler is not None
            assert spec.mode is ToolMode.READ
        refund_spec = registry.spec("prepare_refund")
        assert refund_spec is not None and refund_spec.available
        assert refund_spec.handler is not None and refund_spec.mode is ToolMode.WRITE
        change_spec = registry.spec("prepare_change")
        assert change_spec is not None and change_spec.available
        assert change_spec.handler is not None and change_spec.mode is ToolMode.WRITE
        assert not {
            "book_ticket",
            "submit_order",
            "confirm_order",
            "refund_ticket",
            "submit_transaction",
        } & set(registry.names())
        conversation_id = create_conversation(env.database)
        prepare = prepare_spec.handler
        payload = {
            "trip_id": str(env.plan.id),
            "revision": 1,
            "option_id": str(env.option_id),
            "passenger_ids": [str(env.passengers[0].id)],
        }
        invalid = prepare({"bogus": 1}, _context(env, conversation_id))
        assert invalid.status is ToolStatus.FAILED
        assert invalid.error.code == "INVALID_PARAMS"

        denied = prepare(payload, _context(env, conversation_id, allowed=False))
        assert denied.status is ToolStatus.CONFLICT
        assert denied.error.code == "UNAUTHORIZED_OBJECT"

        mismatch = prepare(
            {**payload, "revision": 2}, _context(env, conversation_id, revision=2)
        )
        assert mismatch.status is ToolStatus.CONFLICT
        assert mismatch.error.code == "REVISION_CONFLICT"
        assert "1" in mismatch.error.message and mismatch.error.retryable is True

        bad_passenger = prepare(
            {**payload, "passenger_ids": [str(uuid.uuid4())]},
            _context(env, conversation_id),
        )
        assert bad_passenger.status is ToolStatus.FAILED
        assert bad_passenger.error.code == "INVALID_PASSENGERS"

        no_result_set = prepare(
            payload,
            _context(env, conversation_id, planning_sets=()),
        )
        assert no_result_set.status is ToolStatus.CONFLICT
        assert no_result_set.error.code == "RESULT_SET_NOT_FOUND"

        cancelled_event = threading.Event()
        cancelled_event.set()
        cancelled = prepare(
            payload, _context(env, conversation_id, cancel_event=cancelled_event)
        )
        assert cancelled.status is ToolStatus.FAILED
        assert cancelled.error.code == "TOOL_CANCELLED"
        assert table_counts(env.database)["pending_operations"] == 0

        missing_trip = uuid.uuid4()
        missing_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=conversation_id,
            allowed_trip_ids=frozenset({missing_trip}),
            trip_revisions={missing_trip: 1},
            planning_sets=(env.result_set,),
        )
        missing = prepare(
            {
                "trip_id": str(missing_trip),
                "revision": 1,
                "option_id": str(env.option_id),
                "passenger_ids": [str(env.passengers[0].id)],
            },
            missing_context,
        )
        assert missing.status is ToolStatus.NO_RESULT and missing.data is None

        ok = prepare(PrepareBookingInput.model_validate(payload), _context(env, conversation_id))
        assert ok.status is ToolStatus.SUCCESS
        assert isinstance(ok, PrepareBookingOutput) and ok.data is not None
        assert ok.data.status == "PENDING" and ok.data.plan_id == env.plan.id
        assert len(ok.data.passengers) == 1 and len(ok.data.tickets) == 1
        assert ok.data.impact is not None
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, ok.data.operation_id)
            assert row is not None and row.status == "PENDING"
            assert row.conversation_id == conversation_id
        assert table_counts(env.database)["orders"] == 0
    finally:
        env.close()


def test_list_orders_and_get_order_details_handlers_read_only(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        list_handler = registry.spec("list_orders").handler
        detail_handler = registry.spec("get_order_details").handler
        assert list_handler is not None and detail_handler is not None
        context = _context(env, create_conversation(env.database))

        empty = list_handler(ListOrdersInput(), context)
        assert empty.status is ToolStatus.NO_RESULT
        assert isinstance(empty, ListOrdersOutput)
        assert empty.data is not None and empty.data.items == []
        invalid_list = list_handler({"bogus": 1}, context)
        assert invalid_list.status is ToolStatus.FAILED
        assert invalid_list.error.code == "INVALID_PARAMS"

        prepared = registry.spec("prepare_booking").handler(
            {
                "trip_id": str(env.plan.id),
                "revision": 1,
                "option_id": str(env.option_id),
                "passenger_ids": [str(item.id) for item in env.passengers],
            },
            context,
        )
        assert prepared.status is ToolStatus.SUCCESS
        result = confirm_booking(env.database, prepared.data.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        order = result.order

        listed = list_handler(ListOrdersInput(status="ISSUED"), context)
        assert listed.status is ToolStatus.SUCCESS
        assert len(listed.data.items) == 1
        summary = listed.data.items[0]
        assert summary.order_id == order.order_id
        assert summary.order_number == order.order_number
        assert summary.title == "武汉 ⇄ 上海"
        assert summary.ticket_count == 4
        assert summary.passenger_names == ["本人", "小王"]

        by_query = list_handler(ListOrdersInput(query=order.order_number.lower()), context)
        assert by_query.status is ToolStatus.SUCCESS
        assert len(by_query.data.items) == 1
        by_passenger = list_handler(ListOrdersInput(query="小王"), context)
        assert by_passenger.status is ToolStatus.SUCCESS
        by_city = list_handler(ListOrdersInput(query="上海"), context)
        assert by_city.status is ToolStatus.SUCCESS
        wrong_date = list_handler(ListOrdersInput(departure_date="2026-12-27"), context)
        assert wrong_date.status is ToolStatus.NO_RESULT
        assert wrong_date.data.items == []
        wrong_status = list_handler(ListOrdersInput(status="REFUNDED"), context)
        assert wrong_status.status is ToolStatus.NO_RESULT
        right_date = list_handler(ListOrdersInput(departure_date="2026-12-25"), context)
        assert right_date.status is ToolStatus.SUCCESS

        found = detail_handler(GetOrderDetailsInput(order_id=order.order_id), context)
        assert found.status is ToolStatus.SUCCESS
        assert isinstance(found, GetOrderDetailsOutput)
        assert found.data is not None
        assert found.data.order_id == order.order_id
        assert len(found.data.tickets) == 4
        assert len(found.data.history) == 1
        assert found.data.history[0].event_type == "BOOKING_ISSUED"

        missing = detail_handler(GetOrderDetailsInput(order_id=uuid.uuid4()), context)
        assert missing.status is ToolStatus.NO_RESULT and missing.data is None
        invalid_detail = detail_handler({"order_id": "not-a-uuid"}, context)
        assert invalid_detail.status is ToolStatus.FAILED
        assert invalid_detail.error.code == "INVALID_PARAMS"
        with env.database.session() as session:
            rows = list(session.scalars(select(PendingOperationRecord)))
            assert len(rows) == 1 and rows[0].status == "SUCCEEDED"
            assert get_order_details(session, order.order_id, now=NOW) is not None
    finally:
        env.close()
