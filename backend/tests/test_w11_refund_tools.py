from __future__ import annotations

import threading
import uuid

import pytest
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import (
    build_refund_env,
    inventory_snapshot,
    ticket_id,
    ticket_status_map,
)

from app.agent.task_graph import (
    TaskDefinition,
    TaskGraph,
    TaskGraphError,
    validate_task_graph,
)
from app.agent.tool_registry import AgentContext, ToolMode, create_tool_registry
from app.core.config import Settings
from app.ticketing.models import PendingOperationRecord
from app.ticketing.refund_schemas import (
    EstimateFeeInput,
    EstimateFeeOutput,
    PrepareRefundInput,
)
from app.ticketing.schemas import PrepareRefundOutput
from app.tool_contract import ToolStatus


def _context(
    env,  # type: ignore[no-untyped-def]
    conversation_id: uuid.UUID,
    *,
    order_allowed: bool = True,
    ticket_ids: list[uuid.UUID] | None = None,
    allow_write: bool = True,
    cancel_event: object | None = None,
) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=conversation_id,
        allowed_order_ids=(
            frozenset({env.order.order_id}) if order_allowed else frozenset()
        ),
        allowed_ticket_ids=frozenset(ticket_ids or []),
        allow_write_tools=allow_write,
        cancel_event=cancel_event,
    )


def test_registry_enables_refund_tools_without_commit_tools(settings: Settings) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        assert len(registry.names()) == 22
        estimate = registry.spec("estimate_fee")
        assert estimate is not None and estimate.available and estimate.handler is not None
        assert estimate.mode is ToolMode.READ
        refund = registry.spec("prepare_refund")
        assert refund is not None and refund.available and refund.handler is not None
        assert refund.mode is ToolMode.WRITE
        change = registry.spec("prepare_change")
        assert change is not None and change.available and change.handler is not None
        assert change.mode is ToolMode.WRITE
        booking = registry.spec("prepare_booking")
        assert booking is not None and booking.mode is ToolMode.WRITE
        assert not {
            "book_ticket",
            "submit_order",
            "confirm_order",
            "refund_ticket",
            "submit_transaction",
        } & set(registry.names())
    finally:
        env.close()


def test_estimate_and_prepare_refund_handlers_validation_and_authorization(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        estimate_handler = registry.spec("estimate_fee").handler
        prepare_handler = registry.spec("prepare_refund").handler
        assert estimate_handler is not None and prepare_handler is not None
        conversation_id = create_conversation(env.database)
        target = ticket_id(env.order, passenger_name="小王", segment_position=2)
        before_counts = table_counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        context = _context(env, conversation_id, ticket_ids=[target])

        invalid = estimate_handler({"bogus": 1}, context)
        assert invalid.status is ToolStatus.FAILED
        assert invalid.error.code == "INVALID_PARAMS"
        denied = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "REFUND",
            },
            _context(env, conversation_id, order_allowed=False),
        )
        assert denied.status is ToolStatus.CONFLICT
        assert denied.error.code == "UNAUTHORIZED_OBJECT"
        missing = estimate_handler(
            {
                "order_id": str(uuid.uuid4()),
                "ticket_ids": [str(target)],
                "action": "REFUND",
            },
            _context(env, conversation_id, order_allowed=False),
        )
        assert missing.status is ToolStatus.NO_RESULT and missing.data is None
        changed = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacement_id": str(uuid.uuid4()),
            },
            context,
        )
        assert changed.status is ToolStatus.NO_RESULT and changed.data is None
        assert table_counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory

        estimated = estimate_handler(
            EstimateFeeInput(
                order_id=env.order.order_id,
                ticket_ids=[target],
                action="REFUND",
            ),
            context,
        )
        assert estimated.status is ToolStatus.SUCCESS
        assert isinstance(estimated, EstimateFeeOutput) and estimated.data is not None
        assert estimated.data.total_fee_fen is not None
        assert estimated.data.items[0].ticket_id == target
        assert estimated.data.fee_rule_version
        assert table_counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses

        cancelled_event = threading.Event()
        cancelled_event.set()
        cancelled = prepare_handler(
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[target]),
            _context(
                env,
                conversation_id,
                ticket_ids=[target],
                cancel_event=cancelled_event,
            ),
        )
        assert cancelled.status is ToolStatus.FAILED
        assert cancelled.error.code == "TOOL_CANCELLED"
        assert table_counts(env.database) == before_counts

        prepare_invalid = prepare_handler({"bogus": 1}, context)
        assert prepare_invalid.status is ToolStatus.FAILED
        assert prepare_invalid.error.code == "INVALID_PARAMS"
        prepare_denied = prepare_handler(
            {"order_id": str(env.order.order_id), "ticket_ids": [str(target)]},
            _context(env, conversation_id, order_allowed=False),
        )
        assert prepare_denied.status is ToolStatus.CONFLICT
        assert prepare_denied.error.code == "UNAUTHORIZED_OBJECT"

        cross_ticket = uuid.uuid4()
        cross_prepare = prepare_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(cross_ticket)],
            },
            _context(env, conversation_id, ticket_ids=[cross_ticket]),
        )
        assert cross_prepare.status is ToolStatus.FAILED
        assert cross_prepare.error.code == "TICKET_NOT_IN_ORDER"

        prepared = prepare_handler(
            PrepareRefundInput(order_id=env.order.order_id, ticket_ids=[target]),
            context,
        )
        assert prepared.status is ToolStatus.SUCCESS
        assert isinstance(prepared, PrepareRefundOutput) and prepared.data is not None
        assert prepared.data.quote_type == "REFUND"
        assert prepared.data.status == "PENDING"
        assert prepared.data.targets == [target]
        after_counts = table_counts(env.database)
        assert after_counts["pending_operations"] == before_counts["pending_operations"] + 1
        assert after_counts["orders"] == before_counts["orders"]
        assert after_counts["tickets"] == before_counts["tickets"]
        assert after_counts["order_events"] == before_counts["order_events"]
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, prepared.data.operation_id)
            assert row is not None
            assert row.type == "REFUND" and row.status == "PENDING"
            assert row.conversation_id == conversation_id
            assert row.order_id == env.order.order_id

        missing_prepare = prepare_handler(
            {"order_id": str(uuid.uuid4()), "ticket_ids": [str(target)]},
            _context(env, conversation_id, order_allowed=False, ticket_ids=[target]),
        )
        assert missing_prepare.status is ToolStatus.NO_RESULT
        assert missing_prepare.data is None
        pending_after = table_counts(env.database)["pending_operations"]
        assert pending_after == after_counts["pending_operations"]
    finally:
        env.close()


def test_write_guard_blocks_prepare_refund_but_allows_readonly_estimate(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="one_way", passenger_count=1)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        target = ticket_id(env.order, passenger_name="本人", segment_position=1)
        guarded = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=create_conversation(env.database),
            allowed_order_ids=frozenset({env.order.order_id}),
            allowed_ticket_ids=frozenset({target}),
            allow_write_tools=False,
        )
        with pytest.raises(TaskGraphError) as blocked:
            validate_task_graph(
                TaskGraph(
                    tasks=[
                        TaskDefinition(
                            task_id="prepare_refund",
                            tool="prepare_refund",
                            params={
                                "order_id": str(env.order.order_id),
                                "ticket_ids": [str(target)],
                            },
                        )
                    ]
                ),
                registry,
                guarded,
            )
        assert blocked.value.code == "WRITE_REPLAY_FORBIDDEN"
        validate_task_graph(
            TaskGraph(
                tasks=[
                    TaskDefinition(
                        task_id="estimate_fee",
                        tool="estimate_fee",
                        params={
                            "order_id": str(env.order.order_id),
                            "ticket_ids": [str(target)],
                            "action": "REFUND",
                        },
                    )
                ]
            ),
            registry,
            guarded,
        )
        with pytest.raises(TaskGraphError) as unavailable:
            validate_task_graph(
                TaskGraph(
                    tasks=[
                        TaskDefinition(
                            task_id="prepare_change",
                            tool="prepare_change",
                            params={},
                        )
                    ]
                ),
                registry,
                guarded,
            )
        assert unavailable.value.code == "WRITE_REPLAY_FORBIDDEN"
        # 写保护拒绝发生在派发前，不写待办/票据/库存。
        assert table_counts(env.database)["pending_operations"] == 1
    finally:
        env.close()


__all__ = []
