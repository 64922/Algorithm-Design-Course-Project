"""W08 #14：在线规划工具/处理器来源选择、故障待确认与只读库存不变量。"""

from __future__ import annotations

import uuid
from datetime import date

import httpx
from online_railway_support import (
    FAKE_APPKEY,
    FIXED_NOW,
    RecordingTransport,
    make_client,
    make_online_settings,
    seeded_database,
    ticket_live_payload,
)
from planning_support import (
    city_location,
    make_passengers,
    make_plan,
    make_segment,
)
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    wait_for_run,
)
from tools_api_support import StaticPlanner, app_with_tools, tool_context_payload

from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import AgentContext, create_tool_registry
from app.conversation import service as conversation_service
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.railway.enums import DataSource, ToolStatus
from app.railway.schemas import SearchTrainsInput


def _state(client, conversation_id: str) -> dict:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _registry_factory(online_settings: Settings, client):
    def factory(database):
        return create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=client,
        )

    return factory


def test_planning_tool_online_failure_records_pending_switch_via_tool_stage(
    settings, monkeypatch
) -> None:
    monkeypatch.setattr(conversation_service, "utc_now", lambda: FIXED_NOW)
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow"))
    )
    client = make_client(transport)
    plan = make_plan(
        [
            make_segment(
                1,
                city_location("武汉"),
                city_location("上海"),
                date(2026, 12, 25),
            )
        ],
        passengers=make_passengers(2),
    )
    planner = StaticPlanner(
        [
            TaskDefinition(
                task_id="plan_trip",
                tool="plan_trip",
                params={"plan": plan.model_dump(mode="json")},
            )
        ]
    )
    model = ControlledModel(chunks=["在线规划失败，请选择重试或切换"])
    with app_with_tools(
        online_settings,
        model,
        registry_factory=_registry_factory(online_settings, client),
        planner=planner,
    ) as (database, _registry, _app, api):
        conversation_id = create_conversation(api)
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[
                    {"kind": "trip", "id": str(plan.id), "revision": 1},
                    *[
                        {"kind": "passenger", "id": str(passenger.id)}
                        for passenger in plan.passengers
                    ],
                ],
            )
        posted = post_message(
            api, conversation_id, "帮我规划武汉到上海", client_message_id="p1"
        )
        run = wait_for_run(api, posted["run_id"])
        assert run["status"] == "COMPLETED"
        state_data = _state(api, conversation_id)
        record = state_data["focus"]["railway_source"]
        assert record["pending_switch"] is True
        assert record["last_error_code"] == "RAILWAY_TIMEOUT"
        assert record["last_error_category"] == "TIMEOUT"
        assert "failed_query" not in record
        assert len(transport.requests) == 1
        payload = tool_context_payload(model.calls[0][0].content)
        task = payload["tasks"][0]
        assert task["tool"] == "plan_trip"
        assert task["status"] == "COMPLETED"
        planning_data = task["data"]["data"]["planning_result"]
        assert planning_data["source"] == "ONLINE_JISU"
        assert planning_data["feasible"] == []
        assert "在线铁路查询失败" in model.calls[0][0].content
        assert "LOCAL_SIMULATED" not in str(planning_data)


def test_tool_handler_respects_context_source_cancel_and_never_mutates_inventory(
    settings,
) -> None:
    online_settings = make_online_settings(
        settings.sqlite_path.parent, settings.database_url
    )
    transport = RecordingTransport(
        lambda request: httpx.Response(200, json=ticket_live_payload())
    )
    client = make_client(transport)
    database = seeded_database(online_settings)
    registry = create_tool_registry(
        database,
        clock=lambda: FIXED_NOW,
        settings=online_settings,
        online_client=client,
    )
    from sqlalchemy import func, select

    from app.railway.models import SimulatedInventory

    with database.session() as session:
        before = session.scalar(
            select(func.coalesce(func.sum(SimulatedInventory.remaining), 0))
        )
    try:
        spec = registry.spec("search_trains")
        assert spec is not None and spec.handler is not None
        payload = SearchTrainsInput(
            origin="武汉",
            destination="上海",
            departure_date="2026-12-25",
            passenger_count=2,
        )
        default_context = AgentContext(
            run_id=uuid.uuid4(), conversation_id=uuid.uuid4()
        )
        local_result = spec.handler(payload, default_context)
        assert local_result.status is ToolStatus.SUCCESS
        assert local_result.data is not None
        assert local_result.data.source is DataSource.LOCAL_SIMULATED
        assert transport.requests == []

        online_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            railway_source="ONLINE_JISU",
        )
        online_result = spec.handler(payload, online_context)
        assert online_result.status is ToolStatus.SUCCESS
        assert online_result.data is not None
        assert online_result.data.source is DataSource.ONLINE_JISU
        assert len(transport.requests) == 1

        cancelled_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            railway_source="ONLINE_JISU",
            cancel_check=lambda: True,
        )
        cancelled = spec.handler(payload, cancelled_context)
        assert cancelled.status is ToolStatus.FAILED
        assert cancelled.data is None
        assert cancelled.error is not None
        assert cancelled.error.code == "RAILWAY_CANCELLED"
        assert len(transport.requests) == 1

        failing_transport = RecordingTransport(
            lambda request: httpx.Response(
                200, json={"status": "104", "msg": "x", "result": ""}
            )
        )
        failing_registry = create_tool_registry(
            database,
            clock=lambda: FIXED_NOW,
            settings=online_settings,
            online_client=make_client(failing_transport),
        )
        failing_spec = failing_registry.spec("search_trains")
        assert failing_spec is not None and failing_spec.handler is not None
        failing_context = AgentContext(
            run_id=uuid.uuid4(),
            conversation_id=uuid.uuid4(),
            railway_source="ONLINE_JISU",
        )
        failed = failing_spec.handler(payload, failing_context)
        assert failed.status is ToolStatus.UNAVAILABLE
        assert failed.error is not None
        assert failed.error.code == "RAILWAY_QUOTA_EXHAUSTED"
        assert failing_context.railway_failures
        failure = failing_context.railway_failures[0]
        assert failure["category"] == "QUOTA_EXHAUSTED"
        assert failure["failed_query"]["origin"] == "武汉"
        assert FAKE_APPKEY not in str(failure)
        with database.session() as session:
            after = session.scalar(
                select(func.coalesce(func.sum(SimulatedInventory.remaining), 0))
            )
    finally:
        database.dispose()

    assert after == before
