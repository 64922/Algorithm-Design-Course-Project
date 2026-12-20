from __future__ import annotations

import threading
import time

from run_support import (
    ControlledModel,
    app_with_model,
    create_conversation,
    iter_sse_events,
    post_message,
    read_all_events,
    terminal_types,
    wait_for_run,
)


def test_cancel_mid_stream_preserves_partial_and_is_idempotent(settings) -> None:
    gate = threading.Event()
    model = ControlledModel(chunks=["部分内容", "不应出现"], gate=gate)
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "取消测试")
        run_id = posted["run_id"]
        assert model.first_sent.wait(timeout=3)

        collected: list[dict[str, object]] = []
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            assert stream.status_code == 200
            events = iter_sse_events(stream.iter_lines())
            while True:
                event = next(events)
                collected.append(event)
                if event["type"] == "message.delta":
                    break
            cancel_result: dict[str, object] = {}

            def cancel() -> None:
                response = client.post(f"/api/runs/{run_id}/cancel")
                cancel_result["status_code"] = response.status_code
                cancel_result["body"] = response.json()

            thread = threading.Thread(target=cancel)
            thread.start()
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert cancel_result["status_code"] == 200
            assert cancel_result["body"] == {"id": run_id, "status": "CANCELLED"}
            for event in events:
                collected.append(event)

        gate.set()
        types = [str(event["type"]) for event in collected]
        assert types[0] == "run.started"
        assert "message.delta" in types
        assert "run.cancelled" in types
        assert types[-3:] == ["task.cancelled", "message.completed", "run.cancelled"]
        assert terminal_types(collected) == ["run.cancelled"]
        assert not any(
            event.get("payload", {}).get("text") == "不应出现"  # type: ignore[union-attr]
            for event in collected
        )
        delta = next(event for event in collected if event["type"] == "message.delta")
        completed = next(event for event in collected if event["type"] == "message.completed")
        assert delta["payload"]["message_id"] == completed["payload"]["message_id"]  # type: ignore[index]
        assert completed["payload"]["status"] == "CANCELLED"  # type: ignore[index]
        assert completed["payload"]["citations"] == []  # type: ignore[index]

        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "CANCELLED"
        assert run["error_code"] is None
        assert run["finished_at"] is not None
        assert run["token_usage"] == {
            "model": "deepseek-mock",
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        assert run["assistant_message_id"] == delta["payload"]["message_id"]  # type: ignore[index]
        assert run["result"] == {"message_id": delta["payload"]["message_id"], "citations": []}  # type: ignore[index]

        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"], item["status"]) for item in items] == [
            ("user", "取消测试", "COMPLETED"),
            ("assistant", "部分内容", "CANCELLED"),
        ]

        replay = read_all_events(client, run_id)
        assert replay == collected
        second_cancel = client.post(f"/api/runs/{run_id}/cancel")
        assert second_cancel.status_code == 200
        assert second_cancel.json() == {"id": run_id, "status": "CANCELLED"}
        assert len(terminal_types(read_all_events(client, run_id))) == 1
        assert len(model.calls) == 1
        items_after = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert [item["content"] for item in items_after] == ["取消测试", "部分内容"]


def test_cancel_before_first_delta_leaves_no_empty_assistant(settings) -> None:
    wait_before_first = threading.Event()
    model = ControlledModel(chunks=["不会发送"], wait_before_first=wait_before_first)
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "提前取消")
        run_id = posted["run_id"]
        assert model.started.wait(timeout=3)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            run = client.get(f"/api/runs/{run_id}").json()
            if run["status"] == "RUNNING" and run["last_sequence"] >= 2:
                break
            time.sleep(0.02)
        response = client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200
        assert response.json() == {"id": run_id, "status": "CANCELLED"}
        wait_before_first.set()

        events = read_all_events(client, run_id)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "task.cancelled",
            "run.cancelled",
        ]
        assert terminal_types(events) == ["run.cancelled"]
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "CANCELLED"
        assert run["assistant_message_id"] is None
        assert run["result"] is None
        assert run["token_usage"] is None
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [("user", "提前取消")]


def test_cancel_after_completion_is_idempotent_without_new_terminal(settings) -> None:
    model = ControlledModel(chunks=["完成"])
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "已完成")
        run_id = posted["run_id"]
        run = wait_for_run(client, run_id)
        assert run["status"] == "COMPLETED"
        before = read_all_events(client, run_id)
        response = client.post(f"/api/runs/{run_id}/cancel")
        assert response.status_code == 200
        assert response.json() == {"id": run_id, "status": "COMPLETED"}
        after = read_all_events(client, run_id)
        assert after == before
        assert terminal_types(after) == ["run.completed"]
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "COMPLETED"
        assert len(model.calls) == 1
