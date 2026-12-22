from __future__ import annotations

import uuid

import pytest
from run_support import (
    ControlledModel,
    capture_railmind_logs,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from test_w10_ticketing_flow import (
    PLAN_TEXT,
    _inventory,
    _send,
    _state,
    _ticket_app,
    _tools,
)
from w11_refund_support import seed_knowledge

from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.ticketing import service as ticketing_service
from app.ticketing.models import PendingOperationRecord


def _buy_and_prepare_refund(client, database, conversation_id: str, tag: str) -> None:
    del database
    _send(client, conversation_id, PLAN_TEXT, f"{tag}-plan")
    _send(client, conversation_id, "按这个方案买往返车票", f"{tag}-book")
    _send(client, conversation_id, "确认模拟购票", f"{tag}-confirm-book")
    prepared = _send(client, conversation_id, "退小王的返程票", f"{tag}-prepare-refund")
    assert "prepare_refund" in _tools(read_all_events(client, prepared["run_id"]))


def test_refund_confirmation_stage_exception_logs_redacted_and_verifies_without_fake_success(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        seed_knowledge(database)
        conversation_id = create_conversation(client, "退票确认异常")
        _buy_and_prepare_refund(client, database, conversation_id, "rf-exc")
        pending = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending is not None and pending.operation_type == "REFUND"
        assert pending.status == "PENDING"
        real = ticketing_service.confirm_refund

        def broken(*_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("sensitive-refund-stage-detail")

        monkeypatch.setattr(ticketing_service, "confirm_refund", broken)
        with capture_railmind_logs() as logs:
            posted = _send(client, conversation_id, "确认退票", "rf-exc-confirm")
        events = read_all_events(client, posted["run_id"])
        failed = [
            event
            for event in events
            if event["type"] == "task.failed"
            and event["payload"].get("tool") == "confirm_pending_operation"
        ]
        assert len(failed) == 1
        assert failed[0]["payload"]["error"]["code"] == "CONFIRMATION_FAILED"
        assert "退票" in failed[0]["payload"]["error"]["message"]
        assert "模拟购票" not in failed[0]["payload"]["error"]["message"]
        trace = client.get(
            f"/api/lab/conversations/{conversation_id}/trace",
            params={"run_id": posted["run_id"]},
        ).json()
        failed_task = next(
            item
            for item in trace["run"]["tasks"]
            if item["tool"] == "confirm_pending_operation"
        )
        assert failed_task["status"] == "FAILED"
        assert failed_task["display_text"] == "确认模拟退票"
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "PENDING"
        assert client.get("/api/orders").json()["items"][0]["status"] == "ISSUED"
        assert any(
            str(pending.operation_id) in item or "RuntimeError" in item for item in logs
        )
        assert all("sensitive-refund-stage-detail" not in item for item in logs)
        assert all("Traceback" not in item for item in logs)

        # 异常后待办仍为 PENDING，恢复后可正常确认一次。
        monkeypatch.setattr(ticketing_service, "confirm_refund", real)
        ok = _send(client, conversation_id, "确认退票", "rf-exc-confirm-ok")
        assert "confirm_pending_operation" in _tools(read_all_events(client, ok["run_id"]))
        assert client.get("/api/orders").json()["items"][0]["status"] == "PARTIALLY_REFUNDED"


def test_refund_cancel_after_commit_syncs_succeeded_state_and_dedupes_order_refs(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ControlledModel(answers=[["已规划"]])
    with _ticket_app(settings, model) as (database, _registry, client, _clock):
        seed_knowledge(database)
        conversation_id = create_conversation(client, "退票取消竞态")
        _send(client, conversation_id, PLAN_TEXT, "rf-race-plan")
        _send(client, conversation_id, "按这个方案买往返车票", "rf-race-book")
        _send(client, conversation_id, "确认模拟购票", "rf-race-buy")
        prepared = _send(client, conversation_id, "退小王的返程票", "rf-race-prepare")
        assert "prepare_refund" in _tools(read_all_events(client, prepared["run_id"]))
        pending = parse_working_memory(_state(client, conversation_id)["focus"]).pending_operation
        assert pending is not None and pending.operation_type == "REFUND"
        inventory_before = _inventory(database)
        real = ticketing_service.confirm_refund

        def commit_then_cancel(*args, **kwargs):  # type: ignore[no-untyped-def]
            outcome = real(*args, **kwargs)
            manager = client.app.state.run_manager  # type: ignore[union-attr]
            for state in list(manager._states.values()):
                if not state.done and state.task is not None:
                    state.cancel_event.set()
            return outcome

        monkeypatch.setattr(ticketing_service, "confirm_refund", commit_then_cancel)
        posted = post_message(
            client, conversation_id, "确认退票", client_message_id="rf-race-confirm"
        )
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "CANCELLED", run
        events = read_all_events(client, posted["run_id"])
        assert any(event["type"] == "run.cancelled" for event in events)
        assert "confirm_pending_operation" in _tools(events)
        detail = client.get("/api/orders").json()["items"]
        assert len(detail) == 1 and detail[0]["status"] == "PARTIALLY_REFUNDED"
        order_id = detail[0]["order_id"]
        with database.session() as session:
            row = session.get(PendingOperationRecord, uuid.UUID(pending.operation_id))
            assert row is not None and row.status == "SUCCEEDED"
        state = _state(client, conversation_id)
        working = parse_working_memory(state["focus"]).pending_operation
        assert working is not None and working.status == "SUCCEEDED"
        assert working.confirmed is True
        order_refs = [ref for ref in state["result_refs"] if ref.get("kind") == "order"]
        assert [ref["id"] for ref in order_refs] == [order_id]
        after_cancel_inventory = _inventory(database)
        assert after_cancel_inventory != inventory_before

        monkeypatch.setattr(ticketing_service, "confirm_refund", real)
        repeat = _send(client, conversation_id, "确认退票", "rf-race-repeat")
        assert "confirm_pending_operation" in _tools(read_all_events(client, repeat["run_id"]))
        repeat_state = _state(client, conversation_id)
        repeat_refs = [
            ref for ref in repeat_state["result_refs"] if ref.get("kind") == "order"
        ]
        assert [ref["id"] for ref in repeat_refs] == [order_id]
        assert _inventory(database) == after_cancel_inventory
        assert len(client.get(f"/api/orders/{order_id}").json()["history"]) == 2
