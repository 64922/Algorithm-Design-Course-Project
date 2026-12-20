from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from app.agent.errors import ErrorInfo, ModelFailure
from app.agent.model import ChatMessage, ChatModel, ModelChunk, TokenUsage
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app


class ControlledModel:
    """测试用受控流模型：不访问网络，可暂停、失败与记录调用上下文。"""

    def __init__(
        self,
        answers: Sequence[Sequence[str]] | None = None,
        *,
        chunks: Sequence[str] | None = None,
        gate: threading.Event | None = None,
        wait_before_first: threading.Event | None = None,
        error_after: ErrorInfo | None = None,
        exception_after: Exception | None = None,
        usage: TokenUsage | None = None,
        model_name: str = "deepseek-mock",
        delay: float = 0.0,
    ) -> None:
        if answers is None:
            answers = [list(chunks) if chunks is not None else ["你好"]]
        self.answers = [list(item) for item in answers]
        self.gate = gate
        self.wait_before_first = wait_before_first
        self.error_after = error_after
        self.exception_after = exception_after
        self.usage = usage
        self.model_name = model_name
        self.delay = delay
        self.calls: list[list[ChatMessage]] = []
        self.started = threading.Event()
        self.first_sent = threading.Event()

    async def stream(self, messages: Sequence[ChatMessage]) -> AsyncIterator[ModelChunk]:
        index = len(self.calls)
        self.calls.append(list(messages))
        self.started.set()
        if self.wait_before_first is not None:
            while not self.wait_before_first.is_set():
                await asyncio.sleep(0.01)
        chunks = self.answers[min(index, len(self.answers) - 1)]
        for chunk_index, text in enumerate(chunks):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield ModelChunk(text=text, model=self.model_name)
            if chunk_index == 0:
                self.first_sent.set()
                if self.gate is not None:
                    while not self.gate.is_set():
                        await asyncio.sleep(0.01)
        if self.error_after is not None:
            raise ModelFailure(self.error_after)
        if self.exception_after is not None:
            raise self.exception_after
        if self.usage is not None:
            yield ModelChunk(model=self.model_name, usage=self.usage)


@contextmanager
def capture_railmind_logs() -> Iterator[list[str]]:
    messages: list[str] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(self.format(record))

    logger = logging.getLogger("railmind")
    handler = _Handler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def create_conversation(client: TestClient, title: str | None = None) -> str:
    payload = {} if title is None else {"title": title}
    response = client.post("/api/conversations", json=payload)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def post_message(
    client: TestClient,
    conversation_id: str,
    content: str,
    *,
    client_message_id: str = "client-1",
    source: str = "text",
) -> dict[str, Any]:
    response = client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={
            "client_message_id": client_message_id,
            "content": content,
            "source": source,
        },
    )
    assert response.status_code == 202, response.text
    return dict(response.json())


@contextmanager
def app_with_model(
    settings: Settings,
    model: ChatModel,
    *,
    max_events: int | None = None,
) -> Iterator[tuple[Any, TestClient]]:
    upgrade_database(settings.database_url)
    app = create_app(settings, chat_model=model)
    if max_events is not None:
        app.state.run_manager.max_events = max_events
    with TestClient(app) as client:
        yield app, client


def _frame_event(frame: dict[str, str]) -> dict[str, Any] | None:
    if not frame or "data" not in frame:
        return None
    parsed = json.loads(frame["data"])
    if "id" in frame:
        parsed["sse_id"] = frame["id"]
    if "event" in frame:
        parsed["sse_event"] = frame["event"]
    return parsed


def iter_sse_events(lines: Iterator[str]) -> Iterator[dict[str, Any]]:
    current: dict[str, str] = {}
    for raw in lines:
        line = raw.rstrip("\r")
        if not line:
            event = _frame_event(current)
            current = {}
            if event is not None:
                yield event
            continue
        if line.startswith(":"):
            continue
        key, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if key == "data" and "data" in current:
            current["data"] += "\n" + value
        else:
            current[key] = value
    event = _frame_event(current)
    if event is not None:
        yield event


def parse_sse_text(text: str) -> list[dict[str, Any]]:
    return list(iter_sse_events(iter(text.splitlines())))


def read_all_events(
    client: TestClient,
    run_id: str,
    *,
    last_event_id: str | None = None,
) -> list[dict[str, Any]]:
    headers = {} if last_event_id is None else {"Last-Event-ID": last_event_id}
    response = client.get(f"/api/runs/{run_id}/events", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse_text(response.text)


def wait_for_run(
    client: TestClient,
    run_id: str,
    statuses: set[str] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    expected = statuses or {"COMPLETED", "FAILED", "CANCELLED"}
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = dict(response.json())
        if last["status"] in expected:
            return last
        time.sleep(0.02)
    raise AssertionError(f"等待执行状态超时：{last}")


def terminal_types(events: list[dict[str, Any]]) -> list[str]:
    return [
        str(event["type"])
        for event in events
        if event["type"] in {"run.completed", "run.failed", "run.cancelled"}
    ]
