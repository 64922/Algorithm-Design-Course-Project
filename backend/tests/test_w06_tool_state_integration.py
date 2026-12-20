from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    wait_for_run,
)
from tools_api_support import FIXED_NOW, StaticPlanner, app_with_tools

from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_schemas import PrepareBookingOutput, QuoteData
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.conversation.state_models import parse_session_memory, parse_working_memory
from app.tool_contract import ToolStatus


def _detail_state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def test_real_search_trains_result_enters_state_and_next_turn_resolves_second(
    settings: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    model = ControlledModel(answers=[["已查询武汉到上海车次"], ["第二趟到达时间如下"]])
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "真实工具展示状态")
        first = post_message(
            client, conversation_id, "查询武汉到上海车次", client_message_id="r1"
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _detail_state(client, conversation_id)
        session = parse_session_memory(state1["focus"])
        assert session.display_collections
        collection = session.display_collections[-1]
        assert collection.kind == "TRAIN"
        assert session.active_collection_id == collection.result_set_id
        assert len(collection.items) >= 2
        expected = collection.items[1]
        assert expected.fields["train_number"]

        second = post_message(
            client, conversation_id, "第二趟几点到", client_message_id="r2"
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"
        state2 = _detail_state(client, conversation_id)
        working = parse_working_memory(state2["focus"])
        assert working.pending_clarifications == []
        assert working.slots["PLAN"]["options_reference"].value == expected.stable_id
        binding = working.reference_bindings[-1]
        assert binding.stable_id == expected.stable_id
        if binding.stale:
            assert binding.requires_revalidation is True
            assert working.revalidation_required
            assert working.revalidation_required[0].stable_id == expected.stable_id
        system = model.calls[1][0].content
        assert expected.stable_id in system
        assert str(expected.fields["train_number"]) in system


def test_injected_prepare_quote_is_persisted_as_unconfirmed_pending(
    settings: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    operation_id = uuid.uuid4()
    passenger_id = uuid.uuid4()
    option_id = uuid.uuid4()
    trip_id = uuid.uuid4()

    def registry_factory(database: Any) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )

        def prepare_handler(payload: Any, _context: Any) -> Any:
            return PrepareBookingOutput(
                status=ToolStatus.SUCCESS,
                data=QuoteData(
                    operation_id=operation_id,
                    quote_type="BOOKING",
                    targets=[passenger_id],
                    fee_fen=12300,
                    difference_fen=None,
                    expires_at=FIXED_NOW,
                    status="PENDING",
                ),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        registry.override("prepare_booking", available=True, handler=prepare_handler)
        return registry

    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="prepare_booking",
                tool="prepare_booking",
                params={
                    "trip_id": str(trip_id),
                    "revision": 1,
                    "option_id": str(option_id),
                    "passenger_ids": [str(passenger_id)],
                },
            )
        ]
    )
    model = ControlledModel(chunks=["请核对报价后确认"])
    with app_with_tools(
        settings, model, registry_factory=registry_factory, planner=planner
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "待确认报价接缝")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[
                    {"kind": "trip", "id": str(trip_id), "revision": 1},
                    {"kind": "option", "id": str(option_id)},
                    {"kind": "passenger", "id": str(passenger_id)},
                ],
            )
        posted = post_message(client, conversation_id, "帮我准备购票")
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        state = _detail_state(client, conversation_id)
        working = parse_working_memory(state["focus"])
        assert working.pending_operation is not None
        assert working.pending_operation.operation_id == str(operation_id)
        assert working.pending_operation.status == "PENDING"
        assert working.pending_operation.confirmed is False


def test_cancelled_round_does_not_persist_tool_display_collections(
    settings: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    gate = threading.Event()
    model = ControlledModel(chunks=["部分回答", "不应出现"], gate=gate)
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "取消不落展示")
        try:
            posted = post_message(
                client, conversation_id, "查询武汉到上海车次", client_message_id="c1"
            )
            assert model.first_sent.wait(timeout=3)
            response = client.post(f"/api/runs/{posted['run_id']}/cancel")
            assert response.status_code == 200
            assert response.json()["status"] == "CANCELLED"
            state = _detail_state(client, conversation_id)
            session = parse_session_memory(state["focus"])
            assert session.display_collections == []
            assert state["summary"] is None
        finally:
            gate.set()
            time.sleep(0.05)
