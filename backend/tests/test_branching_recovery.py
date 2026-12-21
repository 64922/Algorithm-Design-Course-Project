from __future__ import annotations

import threading
import time
import uuid
from typing import Any

from run_support import (
    ControlledModel,
    app_with_model,
    create_conversation,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)

from app.core.config import Settings


def test_last_event_id_rejects_old_run_or_malformed_cursor_and_replays_tail_only(
    settings: Settings,
) -> None:
    model = ControlledModel(chunks=["完成"])
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "游标测试")
        run_id = posted["run_id"]
        assert wait_for_run(client, run_id)["status"] == "COMPLETED"
        events = read_all_events(client, run_id)
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
        assert len({event["sequence"] for event in events}) == len(events)
        assert terminal_types(events) == ["run.completed"]

        tail = read_all_events(client, run_id, last_event_id=events[-2]["event_id"])
        assert tail == [events[-1]]
        assert terminal_types(tail) == ["run.completed"]
        nothing = read_all_events(client, run_id, last_event_id=events[-1]["event_id"])
        assert nothing == []

        old_run = uuid.uuid4()
        for cursor in (
            f"{old_run}:{events[-1]['sequence']}",
            "0",
            str(events[-1]["sequence"]),
            "not-a-cursor",
            f"{run_id}:not-a-sequence",
            f"{run_id}:{len(events) + 5}",
            f"{run_id}:-1",
            f"{run_id}:1:extra",
        ):
            notice = read_all_events(client, run_id, last_event_id=cursor)
            assert len(notice) == 1, (cursor, notice)
            assert notice[0]["type"] == "resync.required"
            assert notice[0]["payload"]["reason"] == "invalid_cursor"
            assert notice[0]["payload"]["last_sequence"] == len(events)
            assert notice[0]["payload"]["status"] == "COMPLETED"
        assert len(model.calls) == 1


def test_buffer_overflow_while_running_resyncs_from_snapshot_cursor(settings: Settings) -> None:
    gate = threading.Event()
    model = ControlledModel(chunks=["片段一", "片段二", "片段三"], gate=gate)
    with app_with_model(settings, model, max_events=2) as (app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "运行中重同步")
        run_id = posted["run_id"]
        assert model.first_sent.wait(timeout=3)
        deadline = time.monotonic() + 3
        snapshot = client.get(f"/api/runs/{run_id}").json()
        while snapshot["last_sequence"] < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
            snapshot = client.get(f"/api/runs/{run_id}").json()
        assert snapshot["last_sequence"] >= 3
        assert snapshot["status"] == "RUNNING"

        resync = read_all_events(client, run_id, last_event_id=f"{run_id}:0")
        assert len(resync) == 1
        assert resync[0]["type"] == "resync.required"
        assert resync[0]["payload"]["reason"] == "buffer_overflow"
        assert resync[0]["payload"]["status"] == "RUNNING"
        last_sequence = resync[0]["payload"]["last_sequence"]
        assert last_sequence >= 3

        # 重读执行、消息和当前计划状态后，用一致快照序号作为 Last-Event-ID 续订。
        fresh_snapshot = client.get(f"/api/runs/{run_id}").json()
        messages_before = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [item["role"] for item in messages_before] == ["user"]
        detail = client.get(f"/api/conversations/{conversation_id}")
        assert detail.status_code == 200
        assert detail.json()["state"]["revision"] >= 1
        cursor = f"{run_id}:{fresh_snapshot['last_sequence']}"

        results: list[list[dict[str, Any]]] = []
        failures: list[BaseException] = []

        def subscribe_tail() -> None:
            try:
                results.append(read_all_events(client, run_id, last_event_id=cursor))
            except BaseException as error:  # pragma: no cover - 测试线程收集异常
                failures.append(error)

        thread = threading.Thread(target=subscribe_tail)
        thread.start()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            state = app.state.run_manager._states.get(uuid.UUID(run_id))
            if state is not None and state.subscribers:
                break
            time.sleep(0.02)
        gate.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert not failures, failures
        tail = results[0]
        assert all(event["sequence"] > last_sequence for event in tail)
        assert [event["sequence"] for event in tail] == sorted(
            {event["sequence"] for event in tail}
        )
        assert terminal_types(tail) == ["run.completed"]
        assert len({event["sequence"] for event in tail}) == len(tail)
        completed = wait_for_run(client, run_id)
        assert completed["status"] == "COMPLETED"
        assert completed["last_sequence"] == tail[-1]["sequence"]
        assert completed["last_sequence"] > last_sequence
        final_items = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [(item["role"], item["content"]) for item in final_items] == [
            ("user", "运行中重同步"),
            ("assistant", "片段一片段二片段三"),
        ]
        assert len(model.calls) == 1
