from __future__ import annotations

import threading
import time
import uuid

from fastapi.testclient import TestClient
from run_support import (
    ControlledModel,
    create_conversation,
    parse_sse_text,
    post_message,
)
from sqlalchemy import literal_column, select

from app.conversation.models import AgentRun, Conversation, Message
from app.core.config import Settings
from app.core.time import utc_now
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app


def _seed_run(
    settings: Settings,
    *,
    status: str,
    client_message_id: str,
    assistant: tuple[str, str] | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    database = Database(settings)
    now = utc_now()
    conversation_id = uuid.uuid4()
    message_id = uuid.uuid4()
    run_id = uuid.uuid4()
    assistant_id = uuid.uuid4()
    try:
        with database.session() as session:
            session.add(
                Conversation(
                    id=conversation_id,
                    title="恢复测试",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                Message(
                    id=message_id,
                    conversation_id=conversation_id,
                    client_message_id=client_message_id,
                    role="user",
                    content="旧问题",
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
                    status=status,
                    started_at=now,
                    finished_at=None,
                    last_sequence=4,
                    token_usage=None,
                    error_code=None,
                )
            )
            if assistant is not None:
                content, assistant_status = assistant
                session.add(
                    Message(
                        id=assistant_id,
                        conversation_id=conversation_id,
                        client_message_id=f"assistant:{run_id}",
                        role="assistant",
                        content=content,
                        citations=[],
                        status=assistant_status,
                        feedback=None,
                        created_at=now,
                    )
                )
    finally:
        database.dispose()
    return conversation_id, message_id, run_id


def test_startup_recovery_marks_stale_runs_without_replay_or_duplicates(settings) -> None:
    upgrade_database(settings.database_url)
    pending_conv, _pending_msg, pending_run = _seed_run(
        settings, status="PENDING", client_message_id="stale-pending"
    )
    running_conv, _running_msg, running_run = _seed_run(
        settings, status="RUNNING", client_message_id="stale-running"
    )
    completed_conv, _completed_msg, completed_run = _seed_run(
        settings,
        status="RUNNING",
        client_message_id="stale-with-assistant",
        assistant=("已有结果", "COMPLETED"),
    )
    model = ControlledModel(chunks=["不应重放"])
    app = create_app(settings, chat_model=model)
    with TestClient(app) as client:
        assert model.calls == []
        for run_id, conversation_id in (
            (pending_run, pending_conv),
            (running_run, running_conv),
        ):
            run = client.get(f"/api/runs/{run_id}").json()
            assert run["status"] == "FAILED"
            assert run["error_code"] == "INTERRUPTED"
            assert run["finished_at"] is not None
            assert run["assistant_message_id"] is None
            assert run["result"] is None
            assert run["last_sequence"] == 4
            items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
            assert [(item["role"], item["content"]) for item in items] == [("user", "旧问题")]
            response = client.get(f"/api/runs/{run_id}/events")
            assert response.status_code == 200
            events = parse_sse_text(response.text)
            assert [event["type"] for event in events] == ["resync.required"]
            assert events[0]["payload"]["reason"] == "buffer_unavailable"
            assert events[0]["payload"]["status"] == "FAILED"
            assert events[0]["payload"]["last_sequence"] == 4

        reconciled = client.get(f"/api/runs/{completed_run}").json()
        assert reconciled["status"] == "COMPLETED"
        assert reconciled["error_code"] is None
        assert reconciled["finished_at"] is not None
        assert reconciled["assistant_message_id"] is not None
        assert reconciled["result"]["message_id"] == reconciled["assistant_message_id"]
        items = client.get(f"/api/conversations/{completed_conv}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [
            ("user", "旧问题"),
            ("assistant", "已有结果"),
        ]

        replay = client.post(
            f"/api/conversations/{pending_conv}/messages",
            json={
                "client_message_id": "stale-pending",
                "content": "旧问题",
                "source": "text",
            },
        )
        assert replay.status_code == 202
        assert replay.json()["run_id"] == str(pending_run)
        assert replay.json()["status"] == "FAILED"
        assert model.calls == []
        items = client.get(f"/api/conversations/{pending_conv}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [("user", "旧问题")]

    database = Database(settings)
    try:
        with database.session() as session:
            assert len(session.scalars(select(AgentRun)).all()) == 3
            assert len(
                session.scalars(
                    select(Message).where(Message.conversation_id == completed_conv)
                ).all()
            ) == 2
    finally:
        database.dispose()


def test_shutdown_cancels_in_flight_run_and_preserves_partial(settings) -> None:
    upgrade_database(settings.database_url)
    gate = threading.Event()
    model = ControlledModel(chunks=["关闭前部分", "不应出现"], gate=gate)
    app = create_app(settings, chat_model=model)
    run_id = ""
    conversation_id = ""
    with TestClient(app) as client:
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "关闭测试")
        run_id = posted["run_id"]
        assert model.first_sent.wait(timeout=3)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            run = client.get(f"/api/runs/{run_id}").json()
            if run["last_sequence"] >= 3:
                break
            time.sleep(0.02)
        assert client.get(f"/api/runs/{run_id}").json()["last_sequence"] >= 3
    gate.set()

    database = Database(settings)
    try:
        with database.session() as session:
            run = session.get(AgentRun, uuid.UUID(run_id))
            assert run is not None
            assert run.status == "CANCELLED"
            assert run.finished_at is not None
            items = session.scalars(
                select(Message)
                .where(Message.conversation_id == uuid.UUID(conversation_id))
                .order_by(Message.created_at.asc(), literal_column("messages.rowid").asc())
            ).all()
            assert [(item.role, item.content, item.status) for item in items] == [
                ("user", "关闭测试", "COMPLETED"),
                ("assistant", "关闭前部分", "CANCELLED"),
            ]
    finally:
        database.dispose()
