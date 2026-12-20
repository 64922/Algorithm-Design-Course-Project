from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta

from run_support import (
    ControlledModel,
    app_with_model,
    create_conversation,
    parse_sse_text,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)

from app.agent.model import TokenUsage


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)
    return parsed


def test_streaming_success_lifecycle_snapshot_and_replay(settings) -> None:
    usage = TokenUsage(
        model="deepseek-flash-2026",
        prompt_tokens=12,
        completion_tokens=5,
        total_tokens=17,
    )
    model = ControlledModel(chunks=["你好", "，世界"], usage=usage)
    with app_with_model(settings, model) as (app, client):
        conversation_id = create_conversation(client, "流式成功")
        posted = post_message(client, conversation_id, "测试问题", client_message_id="c-1")
        assert posted["status"] == "PENDING"
        run_id = posted["run_id"]

        response = client.get(f"/api/runs/{run_id}/events")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        raw_text = response.text
        events = parse_sse_text(raw_text)

        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "message.delta",
            "task.completed",
            "message.completed",
            "run.completed",
        ]
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
        timestamps = []
        for event in events:
            assert event["run_id"] == run_id
            assert event["event_id"] == f"{run_id}:{event['sequence']}"
            assert event["sse_id"] == event["event_id"]
            assert event["sse_event"] == event["type"]
            timestamps.append(_parse_timestamp(event["timestamp"]))
        assert timestamps == sorted(timestamps)
        assert terminal_types(events) == ["run.completed"]

        task_started = events[1]["payload"]
        assert task_started["task_id"] == "answer_generation"
        assert task_started["tool"] == "deepseek_chat"
        assert task_started["display_text"] == "生成回复"
        assert events[4]["payload"] == task_started

        deltas = [event for event in events if event["type"] == "message.delta"]
        assert {event["payload"]["message_id"] for event in deltas} == set(
            [deltas[0]["payload"]["message_id"]]
        )
        assert "".join(event["payload"]["text"] for event in deltas) == "你好，世界"
        assistant_message_id = deltas[0]["payload"]["message_id"]
        completed = next(event for event in events if event["type"] == "message.completed")
        assert completed["payload"]["message_id"] == assistant_message_id
        assert completed["payload"]["citations"] == []
        assert completed["payload"]["status"] == "COMPLETED"
        assert events[-1]["payload"]["status"] == "COMPLETED"

        run = client.get(f"/api/runs/{run_id}").json()
        assert set(run) == {
            "id",
            "conversation_id",
            "status",
            "message_id",
            "assistant_message_id",
            "last_sequence",
            "started_at",
            "finished_at",
            "token_usage",
            "error_code",
            "result",
        }
        assert run["id"] == run_id
        assert run["conversation_id"] == conversation_id
        assert run["status"] == "COMPLETED"
        assert run["message_id"] == posted["message_id"]
        assert run["assistant_message_id"] == assistant_message_id
        assert run["last_sequence"] == len(events)
        _parse_timestamp(run["started_at"])
        _parse_timestamp(run["finished_at"])
        assert run["token_usage"] == {
            "model": "deepseek-flash-2026",
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "total_tokens": 17,
        }
        assert run["error_code"] is None
        assert run["result"] == {"message_id": assistant_message_id, "citations": []}

        messages = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [item["role"] for item in messages] == ["user", "assistant"]
        assert messages[0]["id"] == posted["message_id"]
        assert messages[0]["content"] == "测试问题"
        assert messages[1]["id"] == assistant_message_id
        assert messages[1]["content"] == "你好，世界"
        assert messages[1]["citations"] == []
        assert messages[1]["status"] == "COMPLETED"

        assert len(model.calls) == 1
        sent = model.calls[0]
        assert [message.role for message in sent] == ["system", "user"]
        assert "中文铁路" in sent[0].content
        assert sent[1].content == "测试问题"

        late_events = read_all_events(client, run_id)
        assert late_events == events
        assert len(terminal_types(late_events)) == 1

        after_three = read_all_events(client, run_id, last_event_id=f"{run_id}:3")
        assert [event["sequence"] for event in after_three] == [4, 5, 6, 7]
        after_id = read_all_events(client, run_id, last_event_id=events[4]["event_id"])
        assert [event["sequence"] for event in after_id] == [6, 7]
        assert read_all_events(client, run_id, last_event_id=f"{run_id}:{len(events)}") == []
        assert "Traceback" not in raw_text
        assert str(settings.sqlite_path) not in raw_text
        assert str(app.state.settings.deepseek_model) == "deepseek-flash"


def test_multi_turn_context_idempotency_and_conflict(settings) -> None:
    model = ControlledModel(answers=[["回答一"], ["回答二"]])
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        first = post_message(client, conversation_id, "第一问", client_message_id="msg-1")
        wait_for_run(client, first["run_id"])
        second = post_message(client, conversation_id, "第二问", client_message_id="msg-2")
        wait_for_run(client, second["run_id"])

        assert len(model.calls) == 2
        first_call = model.calls[0]
        assert [(item.role, item.content) for item in first_call[1:]] == [("user", "第一问")]
        second_call = model.calls[1]
        assert [(item.role, item.content) for item in second_call[1:]] == [
            ("user", "第一问"),
            ("assistant", "回答一"),
            ("user", "第二问"),
        ]

        replay = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "msg-1",
                "content": "第一问",
                "source": "text",
            },
        )
        assert replay.status_code == 202
        replay_body = replay.json()
        assert replay_body["message_id"] == first["message_id"]
        assert replay_body["run_id"] == first["run_id"]
        assert replay_body["status"] == "COMPLETED"
        assert len(model.calls) == 2

        conflict = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "msg-1",
                "content": "不同内容",
                "source": "text",
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "CONFLICT"
        assert len(model.calls) == 2

        messages = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in messages] == [
            ("user", "第一问"),
            ("assistant", "回答一"),
            ("user", "第二问"),
            ("assistant", "回答二"),
        ]


def test_events_after_late_subscribe_and_unknown_run_errors(settings) -> None:
    model = ControlledModel(chunks=["完成"])
    with app_with_model(settings, model) as (_app, client):
        missing_id = uuid.uuid4()
        for method, path in (
            ("GET", f"/api/runs/{missing_id}"),
            ("GET", f"/api/runs/{missing_id}/events"),
            ("POST", f"/api/runs/{missing_id}/cancel"),
        ):
            response = client.request(method, path, headers={"X-Request-ID": "req-run-missing"})
            assert response.status_code == 404
            body = response.json()["error"]
            assert body["code"] == "NOT_FOUND"
            assert body["request_id"] == "req-run-missing"
            assert "执行记录不存在" in body["message"]
        invalid = client.get("/api/runs/not-a-uuid")
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"

        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "你好")
        wait_for_run(client, posted["run_id"])
        events = read_all_events(client, posted["run_id"])
        assert len(terminal_types(events)) == 1


def test_bounded_buffer_overflow_requires_resync(settings) -> None:
    model = ControlledModel(chunks=["a", "b", "c", "d"])
    with app_with_model(settings, model, max_events=3) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "缓冲区测试")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        assert run["last_sequence"] >= 9

        resync = read_all_events(client, run_id, last_event_id=f"{run_id}:1")
        assert len(resync) == 1
        notice = resync[0]
        assert notice["type"] == "resync.required"
        assert notice["run_id"] == run_id
        assert notice["sse_event"] == "resync.required"
        assert notice["sse_id"] == notice["event_id"]
        assert notice["event_id"].startswith(f"{run_id}:")
        assert notice["payload"]["reason"] == "buffer_overflow"
        assert notice["payload"]["last_sequence"] == run["last_sequence"]
        assert notice["payload"]["status"] == "COMPLETED"
        _parse_timestamp(notice["timestamp"])

        late = read_all_events(client, run_id)
        assert [event["type"] for event in late] == ["resync.required"]

        snapshot = client.get(f"/api/runs/{run_id}").json()
        assert snapshot["last_sequence"] == run["last_sequence"]
        messages = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert messages[-1]["content"] == "abcd"
        retained = read_all_events(
            client, run_id, last_event_id=f"{run_id}:{run['last_sequence'] - 3}"
        )
        assert [event["sequence"] for event in retained] == [
            run["last_sequence"] - 2,
            run["last_sequence"] - 1,
            run["last_sequence"],
        ]
        completed = next(event for event in retained if event["type"] == "message.completed")
        assert completed["payload"]["message_id"] == snapshot["assistant_message_id"]
        assert retained[-1]["type"] == "run.completed"
        terminal_cursor = read_all_events(
            client, run_id, last_event_id=f"{run_id}:{run['last_sequence']}"
        )
        assert terminal_cursor == []


def test_concurrent_repeat_subscriptions_have_single_terminal(settings) -> None:
    gate = threading.Event()
    model = ControlledModel(chunks=["并发一", "并发二"], gate=gate)
    with app_with_model(settings, model) as (app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "并发订阅")
        run_id = posted["run_id"]
        assert model.first_sent.wait(timeout=3)

        results: list[list[dict[str, object]]] = []
        failures: list[BaseException] = []

        def subscribe() -> None:
            try:
                results.append(read_all_events(client, run_id))
            except BaseException as error:  # pragma: no cover - 测试线程收集异常
                failures.append(error)

        threads = [threading.Thread(target=subscribe) for _ in range(3)]
        for thread in threads:
            thread.start()
        # 等待订阅登记后再放行后续增量。
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            states = getattr(app.state.run_manager, "_states", {})
            state = states.get(uuid.UUID(run_id))
            if state is not None and len(state.subscribers) >= 3:
                break
            time.sleep(0.01)
        gate.set()
        for thread in threads:
            thread.join(timeout=5)
            assert not thread.is_alive()
        assert not failures, failures
        assert len(results) == 3
        for events in results:
            assert [event["sequence"] for event in events] == list(
                range(1, len(events) + 1)
            )
            assert terminal_types(events) == ["run.completed"]  # type: ignore[arg-type]
        baseline = read_all_events(client, run_id)
        for events in results:
            assert events == baseline
        assert len(terminal_types(baseline)) == 1


def test_same_id_during_running_does_not_duplicate_execution(settings) -> None:
    gate = threading.Event()
    model = ControlledModel(chunks=["执行一次"], gate=gate)
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        first = post_message(client, conversation_id, "重复提交", client_message_id="same-run")
        assert model.first_sent.wait(timeout=3)
        replay = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "same-run",
                "content": "重复提交",
                "source": "text",
            },
        )
        assert replay.status_code == 202
        assert replay.json()["run_id"] == first["run_id"]
        assert replay.json()["message_id"] == first["message_id"]
        gate.set()
        wait_for_run(client, first["run_id"])
        assert len(model.calls) == 1
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [item["role"] for item in items] == ["user", "assistant"]



