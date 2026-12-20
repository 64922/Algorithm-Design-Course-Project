from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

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

from app.agent.model import ChatMessage, ModelChunk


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


class _HangingCloseStream:
    def __init__(
        self,
        text: str,
        first_sent: threading.Event,
        close_started: threading.Event,
        release_close: threading.Event,
    ) -> None:
        self._text = text
        self._first_sent = first_sent
        self._close_started = close_started
        self._release_close = release_close
        self._yielded = False

    def __aiter__(self) -> AsyncIterator[ModelChunk]:
        return self

    async def __anext__(self) -> ModelChunk:
        if not self._yielded:
            self._yielded = True
            self._first_sent.set()
            return ModelChunk(text=self._text, model="deepseek-mock")
        while True:
            await asyncio.sleep(0.01)

    async def aclose(self) -> None:
        self._close_started.set()
        while not self._release_close.is_set():
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                continue


class _HangingCloseModel:
    def __init__(self, text: str) -> None:
        self.text = text
        self.first_sent = threading.Event()
        self.close_started = threading.Event()
        self.release_close = threading.Event()

    def stream(self, messages: Sequence[ChatMessage]) -> AsyncIterator[ModelChunk]:
        return _HangingCloseStream(
            self.text, self.first_sent, self.close_started, self.release_close
        )


def test_cancel_timeout_cancels_stuck_close_and_finishes_once(settings) -> None:
    model = _HangingCloseModel("已生成部分")
    with app_with_model(settings, model) as (app, client):
        app.state.run_manager.cancel_grace_seconds = 0.2
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "卡住收尾")
        run_id = posted["run_id"]
        assert model.first_sent.wait(timeout=3)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if client.get(f"/api/runs/{run_id}").json()["last_sequence"] >= 3:
                break
            time.sleep(0.02)

        result: dict[str, Any] = {}

        def cancel() -> None:
            response = client.post(f"/api/runs/{run_id}/cancel")
            result["status_code"] = response.status_code
            result["body"] = response.json()

        thread = threading.Thread(target=cancel)
        thread.start()
        assert model.close_started.wait(timeout=3)
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert result["status_code"] == 200
        assert result["body"] == {"id": run_id, "status": "CANCELLED"}
        model.release_close.set()

        events = read_all_events(client, run_id)
        types = [str(event["type"]) for event in events]
        assert types == [
            "run.started",
            "task.started",
            "message.delta",
            "task.cancelled",
            "message.completed",
            "run.cancelled",
        ]
        assert terminal_types(events) == ["run.cancelled"]
        task_cancelled = events[3]["payload"]
        assert task_cancelled == {
            "task_id": "answer_generation",
            "tool": "deepseek_chat",
            "display_text": "生成回复",
        }
        delta_message_id = events[2]["payload"]["message_id"]
        assert events[4]["payload"]["message_id"] == delta_message_id
        assert events[4]["payload"]["status"] == "CANCELLED"
        assert events[5]["payload"] == {
            "status": "CANCELLED",
            "assistant_message_id": delta_message_id,
        }

        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "CANCELLED"
        assert run["finished_at"] is not None
        assert run["assistant_message_id"] == delta_message_id
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"], item["status"]) for item in items] == [
            ("user", "卡住收尾", "COMPLETED"),
            ("assistant", "已生成部分", "CANCELLED"),
        ]
        second = client.post(f"/api/runs/{run_id}/cancel")
        assert second.json() == {"id": run_id, "status": "CANCELLED"}
        assert terminal_types(read_all_events(client, run_id)) == ["run.cancelled"]


def test_max_states_evicts_oldest_finished_without_breaking_new_runs(settings) -> None:
    model = ControlledModel(answers=[["一"], ["二"], ["三"], ["四"]])
    with app_with_model(settings, model) as (app, client):
        app.state.run_manager.max_states = 2
        conversation_id = create_conversation(client)
        run_ids: list[str] = []
        for index in range(1, 5):
            posted = post_message(
                client, conversation_id, f"第{index}问", client_message_id=f"m-{index}"
            )
            assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
            run_ids.append(posted["run_id"])
            if index == 3:
                states = app.state.run_manager._states
                assert len(states) == 2
                assert uuid.UUID(run_ids[0]) not in states
                assert uuid.UUID(run_ids[1]) in states
                assert uuid.UUID(run_ids[2]) in states

        assert len(app.state.run_manager._states) == 2
        evicted = read_all_events(client, run_ids[0])
        assert [event["type"] for event in evicted] == ["resync.required"]
        assert evicted[0]["payload"]["reason"] == "buffer_unavailable"
        assert evicted[0]["payload"]["status"] == "COMPLETED"
        latest = read_all_events(client, run_ids[3])
        assert terminal_types(latest) == ["run.completed"]
        assert client.get(f"/api/runs/{run_ids[3]}").json()["status"] == "COMPLETED"
        assert len(model.calls) == 4
