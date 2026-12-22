from __future__ import annotations

import threading
import uuid

import pytest
from w10_ticketing_support import NOW, create_conversation, table_counts
from w11_refund_support import inventory_snapshot, ticket_status_map
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
)

from app.agent.task_graph import (
    TaskDefinition,
    TaskGraph,
    TaskGraphError,
    validate_task_graph,
)
from app.agent.tool_registry import AgentContext, ToolMode, create_tool_registry
from app.agent.tool_schemas import PrepareChangeOutput
from app.core.config import Settings
from app.ticketing import service as ticketing_service
from app.ticketing.change_schemas import TicketReplacement
from app.ticketing.models import PendingOperationRecord
from app.tool_contract import ToolStatus


def _context(
    env,  # type: ignore[no-untyped-def]
    conversation_id: uuid.UUID,
    *,
    order_allowed: bool = True,
    candidate_ids: list[uuid.UUID] | None = None,
    allow_write: bool = True,
    cancel_event: object | None = None,
) -> AgentContext:
    return AgentContext(
        run_id=uuid.uuid4(),
        conversation_id=conversation_id,
        allowed_order_ids=(
            frozenset({env.order.order_id}) if order_allowed else frozenset()
        ),
        allowed_ticket_ids=frozenset(item.ticket_id for item in env.order.tickets),
        allowed_candidate_ids=frozenset(candidate_ids or []),
        allow_write_tools=allow_write,
        cancel_event=cancel_event,
    )


def test_registry_enables_prepare_change_as_write_without_commit_tools(
    settings: Settings,
) -> None:
    env = build_change_env(settings, mode="one_way", passenger_count=1)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        assert len(registry.names()) == 22
        change = registry.spec("prepare_change")
        assert change is not None and change.available and change.handler is not None
        assert change.mode is ToolMode.WRITE
        estimate = registry.spec("estimate_fee")
        assert estimate is not None and estimate.mode is ToolMode.READ
        assert not {
            "book_ticket",
            "submit_order",
            "confirm_order",
            "refund_ticket",
            "submit_change",
            "submit_transaction",
        } & set(registry.names())
    finally:
        env.close()


def test_estimate_and_prepare_change_handlers_validation_authorization_and_cancel(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        estimate_handler = registry.spec("estimate_fee").handler
        prepare_handler = registry.spec("prepare_change").handler
        assert estimate_handler is not None and prepare_handler is not None
        conversation_id = create_conversation(env.database)
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, price, _ = pick_replacement(env.database, target)
        before_counts = table_counts(env.database)
        before_inventory = inventory_snapshot(env.database)
        before_statuses = ticket_status_map(env.database)
        context = _context(env, conversation_id, candidate_ids=[candidate_id])

        invalid = estimate_handler({"bogus": 1}, context)
        assert invalid.status is ToolStatus.FAILED
        assert invalid.error.code == "INVALID_PARAMS"
        denied = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacement_id": str(candidate_id),
                "replacement_seat_type": seat_type.value,
            },
            _context(env, conversation_id, order_allowed=False, candidate_ids=[candidate_id]),
        )
        assert denied.status is ToolStatus.CONFLICT
        assert denied.error.code == "UNAUTHORIZED_OBJECT"
        denied_candidate = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacement_id": str(candidate_id),
                "replacement_seat_type": seat_type.value,
            },
            _context(env, conversation_id, candidate_ids=[]),
        )
        assert denied_candidate.status is ToolStatus.CONFLICT
        assert denied_candidate.error.code == "UNAUTHORIZED_OBJECT"
        missing_candidate = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacement_id": str(uuid.uuid4()),
                "replacement_seat_type": seat_type.value,
            },
            context,
        )
        assert missing_candidate.status is ToolStatus.NO_RESULT
        estimated = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacement_id": str(candidate_id),
                "replacement_seat_type": seat_type.value,
            },
            context,
        )
        assert estimated.status is ToolStatus.SUCCESS and estimated.data is not None
        assert estimated.data.action == "CHANGE"
        assert estimated.data.items[0].ticket_id == target
        assert estimated.data.items[0].new_price_fen == price
        assert estimated.data.fee_rule_version
        assert table_counts(env.database) == before_counts
        assert inventory_snapshot(env.database) == before_inventory
        assert ticket_status_map(env.database) == before_statuses

        # 逐票替换列表形式
        estimated_batch = estimate_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "action": "CHANGE",
                "replacements": [
                    TicketReplacement(
                        ticket_id=target,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    ).model_dump(mode="json")
                ],
            },
            context,
        )
        assert estimated_batch.status is ToolStatus.SUCCESS
        assert table_counts(env.database) == before_counts

        prepare_invalid = prepare_handler({"bogus": 1}, context)
        assert prepare_invalid.status is ToolStatus.FAILED
        assert prepare_invalid.error.code == "INVALID_PARAMS"
        prepare_denied = prepare_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "replacements": [
                    TicketReplacement(
                        ticket_id=target,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    ).model_dump(mode="json")
                ],
            },
            _context(env, conversation_id, order_allowed=False, candidate_ids=[candidate_id]),
        )
        assert prepare_denied.status is ToolStatus.CONFLICT
        assert prepare_denied.error.code == "UNAUTHORIZED_OBJECT"
        cancelled_event = threading.Event()
        cancelled_event.set()
        cancelled = prepare_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "replacements": [
                    TicketReplacement(
                        ticket_id=target,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    ).model_dump(mode="json")
                ],
            },
            _context(
                env,
                conversation_id,
                candidate_ids=[candidate_id],
                cancel_event=cancelled_event,
            ),
        )
        assert cancelled.status is ToolStatus.FAILED
        assert cancelled.error.code == "TOOL_CANCELLED"
        assert table_counts(env.database) == before_counts
        prepared = prepare_handler(
            {
                "order_id": str(env.order.order_id),
                "ticket_ids": [str(target)],
                "replacements": [
                    TicketReplacement(
                        ticket_id=target,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    ).model_dump(mode="json")
                ],
            },
            context,
        )
        assert prepared.status is ToolStatus.SUCCESS
        assert isinstance(prepared, PrepareChangeOutput) and prepared.data is not None
        assert prepared.data.quote_type == "CHANGE"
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
            assert row is not None and row.type == "CHANGE"
            assert row.status == "PENDING" and row.conversation_id == conversation_id
            assert row.order_id == env.order.order_id
        missing_prepare = prepare_handler(
            {
                "order_id": str(uuid.uuid4()),
                "ticket_ids": [str(target)],
                "replacements": [
                    TicketReplacement(
                        ticket_id=target,
                        candidate_id=candidate_id,
                        seat_type=seat_type,
                    ).model_dump(mode="json")
                ],
            },
            _context(env, conversation_id, order_allowed=False, candidate_ids=[candidate_id]),
        )
        assert missing_prepare.status is ToolStatus.NO_RESULT
        assert missing_prepare.data is None
    finally:
        env.close()


def test_write_guard_blocks_prepare_change_but_allows_readonly_change_estimate(
    settings: Settings,
) -> None:
    env = build_change_env(settings, mode="one_way", passenger_count=1)
    try:
        registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
        target = order_ticket(env.order, passenger_name="本人", segment_position=1)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        conversation_id = create_conversation(env.database)
        guarded = _context(
            env,
            conversation_id,
            candidate_ids=[candidate_id],
            allow_write=False,
        )
        with pytest.raises(TaskGraphError) as blocked:
            validate_task_graph(
                TaskGraph(
                    tasks=[
                        TaskDefinition(
                            task_id="prepare_change",
                            tool="prepare_change",
                            params={
                                "order_id": str(env.order.order_id),
                                "ticket_ids": [str(target)],
                                "replacements": [
                                    TicketReplacement(
                                        ticket_id=target,
                                        candidate_id=candidate_id,
                                        seat_type=seat_type,
                                    ).model_dump(mode="json")
                                ],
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
                            "action": "CHANGE",
                            "replacement_id": str(candidate_id),
                            "replacement_seat_type": seat_type.value,
                        },
                    )
                ]
            ),
            registry,
            guarded,
        )
        assert table_counts(env.database)["pending_operations"] == 1
        # 未授权替代车次被图校验拒绝
        with pytest.raises(TaskGraphError) as unauthorized:
            validate_task_graph(
                TaskGraph(
                    tasks=[
                        TaskDefinition(
                            task_id="estimate_fee",
                            tool="estimate_fee",
                            params={
                                "order_id": str(env.order.order_id),
                                "ticket_ids": [str(target)],
                                "action": "CHANGE",
                                "replacement_id": str(uuid.uuid4()),
                                "replacement_seat_type": seat_type.value,
                            },
                        )
                    ]
                ),
                registry,
                guarded,
            )
        assert unauthorized.value.code == "UNAUTHORIZED_OBJECT"
    finally:
        env.close()


def test_list_change_candidates_returns_multiple_local_alternatives(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        with env.database.session() as session:
            data = ticketing_service.list_change_candidates(
                session,
                order_id=env.order.order_id,
                ticket_id=target,
                now=NOW,
            )
        assert data.order_id == env.order.order_id and data.ticket_id == target
        assert len(data.items) >= 1
        trains = {item.train_number for item in data.items}
        assert len(trains) >= 1
        assert all(item.price_fen >= 0 and item.remaining >= 1 for item in data.items)
        assert all(item.source.value == "LOCAL_SIMULATED" for item in data.items)
    finally:
        env.close()
