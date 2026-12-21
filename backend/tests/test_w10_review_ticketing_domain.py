from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from pydantic import ValidationError
from run_support import capture_railmind_logs
from sqlalchemy import select, text
from w10_ticketing_support import (
    NOW,
    build_ticketing_env,
    create_conversation,
    make_quote,
    table_counts,
)

from app.core.config import Settings
from app.ticketing import booking_confirm as booking_module
from app.ticketing.errors import TicketValidationError
from app.ticketing.models import PendingOperationRecord
from app.ticketing.schemas import PrepareBookingInput
from app.ticketing.service import (
    confirm_booking,
    mark_pending_terminal,
    prepare_booking,
)


def _inventory_all(database) -> dict[tuple[str, str], int | None]:  # type: ignore[no-untyped-def]
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }


def _prepare(env, *, passenger_ids=None, segments=None, conversation_id=None):  # type: ignore[no-untyped-def]
    if conversation_id is None:
        conversation_id = create_conversation(env.database)
    with env.database.session() as session:
        quote = prepare_booking(
            session,
            env.request(passenger_ids=passenger_ids, segment_positions=segments),
            conversation_id=conversation_id,
            planning_sets=[env.result_set],
            now=NOW,
        )
    return quote, conversation_id


def test_prepare_segment_positions_scope_quote_snapshot_confirm_order_and_inventory(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        before = _inventory_all(env.database)
        quote, _ = _prepare(env, segments=[1])
        assert quote.segment_positions == [1]
        assert len(quote.tickets) == 2
        assert {item.segment_position for item in quote.tickets} == {1}
        assert [item.display_name for item in quote.passengers] == ["本人", "小王"]
        assert quote.total_amount_fen == sum(item.price_fen for item in quote.tickets)
        assert quote.impact is not None
        assert quote.impact.ticket_count == 2
        assert len(quote.impact.local_inventory_deductions) == 1
        assert quote.impact.local_inventory_deductions[0].segment_position == 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            assert row.quote["segment_positions"] == [1]
            assert len(row.quote["tickets"]) == 2
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        assert len(result.order.tickets) == 2
        assert {item.segment_position for item in result.order.tickets} == {1}
        assert result.order.total_amount_fen == quote.total_amount_fen
        assert len(result.order.history) == 1
        assert len(result.order.history[0].ticket_ids) == 2
        after = _inventory_all(env.database)
        changed = {key for key in before if before[key] != after[key]}
        assert len(changed) == 1
        changed_key = next(iter(changed))
        assert before[changed_key] is not None and after[changed_key] == before[changed_key] - 2
        deduction = quote.impact.local_inventory_deductions[0]
        assert changed == {(deduction.service_id.hex, deduction.seat_type.value)}

        # 只买返程（第 2 段）同样仅作用于所选段。
        quote2, _ = _prepare(env, segments=[2])
        assert quote2.segment_positions == [2]
        assert len(quote2.tickets) == 2
        assert {item.segment_position for item in quote2.tickets} == {2}
        result2 = confirm_booking(env.database, quote2.operation_id, now=NOW)
        assert result2.succeeded and result2.order is not None
        assert len(result2.order.tickets) == 2
        assert {item.segment_position for item in result2.order.tickets} == {2}
    finally:
        env.close()


def test_prepare_segment_positions_single_passenger_and_transfer_counts(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        subset = env.passengers[:1]
        quote, _ = _prepare(env, passenger_ids=[subset[0].id], segments=[1])
        assert len(quote.tickets) == 1
        assert quote.tickets[0].passenger_id == subset[0].id
        assert quote.tickets[0].segment_position == 1
        # 兼容缺省：不传 segment_positions 仍为全段（单人两段两票）。
        full, _ = _prepare(env, passenger_ids=[subset[0].id])
        assert full.segment_positions == [1, 2]
        assert len(full.tickets) == 2
    finally:
        env.close()

    transfer = build_ticketing_env(settings, mode="transfer", passenger_count=1)
    try:
        quote, _ = _prepare(transfer)
        assert quote.segment_positions == [1]
        assert len(quote.tickets) == 2
        assert {(item.segment_position, item.leg_position) for item in quote.tickets} == {
            (1, 1),
            (1, 2),
        }
        result = confirm_booking(transfer.database, quote.operation_id, now=NOW)
        assert result.succeeded and result.order is not None
        assert len(result.order.tickets) == 2
    finally:
        transfer.close()


def test_segment_positions_validation_and_missing_plan_segment(settings: Settings) -> None:
    for bad in ([], [0], [5], [1, 1], ["1"], [True]):
        with pytest.raises(ValidationError):
            PrepareBookingInput.model_validate(
                {
                    "trip_id": str(uuid.uuid4()),
                    "revision": 1,
                    "option_id": str(uuid.uuid4()),
                    "passenger_ids": [str(uuid.uuid4())],
                    "segment_positions": bad,
                }
            )
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        conversation_id = create_conversation(env.database)
        with pytest.raises(TicketValidationError) as caught:
            _prepare(env, segments=[3], conversation_id=conversation_id)
        assert caught.value.code == "INVALID_SEGMENTS"
        with env.database.session() as session:
            rows = list(
                session.scalars(
                    select(PendingOperationRecord).where(
                        PendingOperationRecord.conversation_id == conversation_id
                    )
                )
            )
            assert rows == []
        assert table_counts(env.database)["orders"] == 0
    finally:
        env.close()


def test_mark_terminal_conditional_update_is_single_winner_and_preserves_terminal(
    settings: Settings,
) -> None:
    from app.ticketing import confirmation_common

    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, _ = make_quote(env)
        barrier = threading.Barrier(4)

        def mark(index: int):  # type: ignore[no-untyped-def]
            barrier.wait(timeout=5)
            target = ("FAILED", "CANCELLED", "EXPIRED", "INVALIDATED")[index]
            return confirmation_common.mark_terminal(
                env.database,
                quote.operation_id,
                target,  # type: ignore[arg-type]
                reason_code="RACE",
                message="并发终态",
                now=NOW,
            )

        with ThreadPoolExecutor(max_workers=4) as executor:
            outcomes = list(executor.map(mark, range(4)))
        winners = [item for item in outcomes if item is not None]
        assert len(winners) == 1
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None
            assert row.status in {"FAILED", "CANCELLED", "EXPIRED", "INVALIDATED"}
            assert row.result["status"] == row.status
            assert row.result["reason_code"] == "RACE"
        again = confirmation_common.mark_terminal(
            env.database,
            quote.operation_id,
            "FAILED",
            reason_code="SECOND",
            message="不得覆盖",
            now=NOW + timedelta(seconds=1),
        )
        assert again is None
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.result["reason_code"] == "RACE"
        snapshot = mark_pending_terminal(
            env.database,
            create_conversation(env.database),
            quote.operation_id,
            status="CANCELLED",
            reason_code="WRONG_CONVERSATION",
            message="无关会话不能覆盖",
            now=NOW,
        )
        assert snapshot is None
        assert table_counts(env.database)["orders"] == 0
    finally:
        env.close()


def test_confirmation_exception_logs_redacted_verifies_commit_and_marks_failed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, _ = make_quote(env)
        original = booking_module._execute_short_transaction

        def crash_before_commit(database, operation_id, now):  # type: ignore[no-untyped-def]
            raise RuntimeError("secret-token-123")

        monkeypatch.setattr(booking_module, "_execute_short_transaction", crash_before_commit)
        with capture_railmind_logs() as logs:
            failed = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert failed.succeeded is False and failed.status == "FAILED"
        assert "已回滚" not in failed.message
        assert "核对" in failed.message
        assert any(
            str(quote.operation_id) in item and "RuntimeError" in item for item in logs
        )
        assert all("secret-token-123" not in item for item in logs)
        assert all("Traceback" not in item for item in logs)
        with env.database.session() as session:
            row = session.get(PendingOperationRecord, quote.operation_id)
            assert row is not None and row.status == "FAILED"
            assert "已回滚" not in row.result["message"]

        # 异常发生在提交之后：先核实实际状态，返回真实成功结果而非伪造失败。
        quote2, _ = make_quote(env)
        call_count = {"value": 0}

        def crash_after_commit(database, operation_id, now):  # type: ignore[no-untyped-def]
            outcome = original(database, operation_id, now)
            call_count["value"] += 1
            if call_count["value"] == 1:
                raise RuntimeError("commit-then-raise")
            return outcome

        monkeypatch.setattr(
            booking_module, "_execute_short_transaction", crash_after_commit
        )
        with capture_railmind_logs() as logs2:
            succeeded = confirm_booking(env.database, quote2.operation_id, now=NOW)
        assert succeeded.succeeded is True and succeeded.order is not None
        assert len(succeeded.order.tickets) == 1
        assert table_counts(env.database)["orders"] == 1
        assert any("RuntimeError" in item for item in logs2)
    finally:
        env.close()
