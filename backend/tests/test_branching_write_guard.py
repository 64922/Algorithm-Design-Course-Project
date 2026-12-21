from __future__ import annotations

import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from tools_api_support import FIXED_NOW, StaticPlanner, app_with_tools

from app.agent.execution_store import list_tool_executions
from app.agent.task_graph import TaskDefinition
from app.agent.tool_registry import ToolRegistry, create_tool_registry
from app.agent.tool_schemas import SaveTripData, SaveTripOutput
from app.conversation.state import update_conversation_state
from app.core.config import Settings
from app.database.session import Database
from app.tool_contract import ToolStatus


def _write_registry(settings: Settings, writes: dict[str, int], *, lose_response: bool = False):
    def registry_factory(database: Database) -> ToolRegistry:
        registry = create_tool_registry(
            database, clock=lambda: FIXED_NOW, settings=settings
        )

        def save_handler(payload: Any, _context: Any) -> Any:
            writes["count"] += 1
            if lose_response:
                raise RuntimeError("响应丢失，但写入已经提交")
            return SaveTripOutput(
                status=ToolStatus.SUCCESS,
                data=SaveTripData(trip_id=payload.trip_id, revision=payload.revision),
                error=None,
                missing_fields=[],
                degraded=False,
            )

        registry.override("save_trip", available=True, handler=save_handler)
        return registry

    return registry_factory


def _save_planner(trip_id: uuid.UUID) -> StaticPlanner:
    return StaticPlanner(
        [
            TaskDefinition(
                task_id="save_plan",
                tool="save_trip",
                params={"trip_id": str(trip_id), "revision": 1, "title": "分支保存"},
            )
        ]
    )


def test_edit_regenerate_retry_do_not_replay_write_tool(settings: Settings) -> None:
    writes = {"count": 0}
    trip_id = uuid.uuid4()
    model = ControlledModel(
        answers=[["保存成功"], ["编辑回答"], ["重新生成回答"], ["重试回答"]]
    )
    with app_with_tools(
        settings,
        model,
        registry_factory=_write_registry(settings, writes),
        planner=_save_planner(trip_id),
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "写操作不重放")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[{"kind": "plan", "id": str(trip_id), "revision": 1}],
            )
        posted = post_message(
            client, conversation_id, "保存计划", client_message_id="w1"
        )
        assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
        assert writes["count"] == 1
        records = list_tool_executions(database, uuid.UUID(posted["run_id"]))
        assert len(records) == 1 and records[0].tool_name == "save_trip"
        assert records[0].status == "COMPLETED"

        target = posted["message_id"]
        for index, (action, content) in enumerate(
            (("EDIT", "编辑后的保存"), ("REGENERATE", None), ("RETRY", None)), start=1
        ):
            payload: dict[str, Any] = {
                "client_message_id": f"branch-w-{index}",
                "action": action,
                "source": "text",
            }
            if content is not None:
                payload["content"] = content
            response = client.post(
                f"/api/conversations/{conversation_id}/messages/{target}/versions",
                json=payload,
            )
            assert response.status_code == 202, response.text
            body = response.json()
            assert wait_for_run(client, body["run_id"])["status"] == "COMPLETED"
            assert writes["count"] == 1
            assert list_tool_executions(database, uuid.UUID(body["run_id"])) == []
            events = read_all_events(client, body["run_id"])
            assert not any(
                event["type"] in {"task.started", "task.completed"}
                and event["payload"].get("tool") == "save_trip"
                for event in events
            )
            system = model.calls[index][0].content
            assert "WRITE_REPLAY_FORBIDDEN" in system
            view = client.get(
                f"/api/conversations/{conversation_id}/branches"
            ).json()["items"]
            assert view[-1]["answer"] == ("编辑回答", "重新生成回答", "重试回答")[
                index - 1
            ]
            target = body["message_id"]


def test_guarded_retry_message_blocks_write_tool(settings: Settings) -> None:
    writes = {"count": 0}
    trip_id = uuid.uuid4()
    model = ControlledModel(answers=[["重试不重放"]])
    with app_with_tools(
        settings,
        model,
        registry_factory=_write_registry(settings, writes),
        planner=_save_planner(trip_id),
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "重试消息写保护")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[{"kind": "plan", "id": str(trip_id), "revision": 1}],
            )
        response = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "retry-guarded-1",
                "content": "保存计划",
                "source": "text",
                "write_guard": True,
            },
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        assert wait_for_run(client, run_id)["status"] == "COMPLETED"
        assert writes["count"] == 0
        assert list_tool_executions(database, uuid.UUID(run_id)) == []
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[0][0].content
        detail = client.get(f"/api/conversations/{conversation_id}").json()
        assert run_id in detail["state"]["focus"]["write_guarded_run_ids"]


def test_committed_write_with_lost_response_has_no_duplicate_effect(settings: Settings) -> None:
    writes = {"count": 0}
    trip_id = uuid.uuid4()
    model = ControlledModel(answers=[["已提交，可查询订单"], ["重新生成不重放"]])
    with app_with_tools(
        settings,
        model,
        registry_factory=_write_registry(settings, writes, lose_response=True),
        planner=_save_planner(trip_id),
    ) as (database, _registry, _app, client):
        conversation_id = create_conversation(client, "已提交回复丢失")
        with database.session() as session:
            update_conversation_state(
                session,
                uuid.UUID(conversation_id),
                result_refs=[{"kind": "plan", "id": str(trip_id), "revision": 1}],
            )
        posted = post_message(
            client, conversation_id, "保存计划", client_message_id="lost-1"
        )
        run = wait_for_run(client, posted["run_id"])
        assert run["status"] == "COMPLETED"
        assert writes["count"] == 1
        events = read_all_events(client, posted["run_id"])
        failed = [
            event
            for event in events
            if event["type"] == "task.failed"
            and event["payload"].get("tool") == "save_trip"
        ]
        assert len(failed) == 1
        assert failed[0]["payload"]["error"]["code"] == "TOOL_EXECUTION_FAILED"
        records = list_tool_executions(database, uuid.UUID(posted["run_id"]))
        assert len(records) == 1
        assert records[0].status == "FAILED"

        replay = post_message(
            client, conversation_id, "保存计划", client_message_id="lost-1"
        )
        assert replay["run_id"] == posted["run_id"]
        assert replay["status"] == "COMPLETED"
        assert writes["count"] == 1
        assert len(model.calls) == 1

        regenerated = client.post(
            f"/api/conversations/{conversation_id}/messages/{posted['message_id']}/versions",
            json={
                "client_message_id": "lost-regen",
                "action": "REGENERATE",
                "source": "text",
            },
        )
        assert regenerated.status_code == 202, regenerated.text
        assert wait_for_run(client, regenerated.json()["run_id"])["status"] == "COMPLETED"
        assert writes["count"] == 1
        assert "WRITE_REPLAY_FORBIDDEN" in model.calls[1][0].content


def test_restart_recovery_checks_persisted_result_without_replaying_write(
    settings: Settings,
) -> None:
    from fastapi.testclient import TestClient

    from app.conversation.models import AgentRun, Conversation, Message
    from app.core.time import utc_now
    from app.database.migrate import upgrade_database
    from app.main import create_app

    upgrade_database(settings.database_url)
    database = Database(settings)
    now = utc_now()
    conversation_id = uuid.uuid4()
    message_id = uuid.uuid4()
    run_id = uuid.uuid4()
    try:
        with database.session() as session:
            session.add(
                Conversation(
                    id=conversation_id,
                    title="重启核对",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                Message(
                    id=message_id,
                    conversation_id=conversation_id,
                    client_message_id="restart-1",
                    role="user",
                    content="保存计划",
                    citations=[],
                    status="COMPLETED",
                    feedback=None,
                    created_at=now,
                )
            )
            session.flush()
            session.add(
                AgentRun(
                    id=run_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    status="RUNNING",
                    started_at=now,
                    finished_at=None,
                    last_sequence=3,
                    token_usage=None,
                    error_code=None,
                )
            )
    finally:
        database.dispose()

    writes = {"count": 0}
    trip_id = uuid.uuid4()
    model = ControlledModel(answers=[["不应重放"]])
    app = create_app(
        settings,
        chat_model=model,
        tool_registry=_write_registry(settings, writes)(Database(settings)),
        tool_planner=_save_planner(trip_id),
    )
    with TestClient(app) as client:
        assert writes["count"] == 0
        assert model.calls == []
        recovered = client.get(f"/api/runs/{run_id}").json()
        assert recovered["status"] == "FAILED"
        assert recovered["error_code"] == "INTERRUPTED"
        assert recovered["last_sequence"] == 3
        items = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [
            ("user", "保存计划")
        ]
        replay = post_message(
            client, str(conversation_id), "保存计划", client_message_id="restart-1"
        )
        assert replay["run_id"] == str(run_id)
        assert replay["status"] == "FAILED"
        assert writes["count"] == 0
        assert model.calls == []
