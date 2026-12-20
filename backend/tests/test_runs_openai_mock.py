from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from run_support import (
    capture_railmind_logs,
    create_conversation,
    parse_sse_text,
    post_message,
    terminal_types,
    wait_for_run,
)

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app

SECRET = "sk-test-secret-not-real"


def _chunk(
    *,
    model: str,
    content: str | None = None,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": 1700000000,
        "model": model,
    }
    if usage is not None:
        payload["choices"] = []
        payload["usage"] = usage
    else:
        delta: dict[str, Any] = {}
        if content is not None:
            delta["content"] = content
        payload["choices"] = [
            {"index": 0, "delta": delta, "finish_reason": finish_reason}
        ]
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class _MockServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _MockHandler)
        self.mode = "success"
        self.delay = 0.9
        self.requests: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.headers_seen: list[dict[str, str]] = []

    @property
    def base_url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server: _MockServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def _json_error(self, status: int, message: str) -> None:
        body = json.dumps(
            {"error": {"message": message, "type": "mock_error", "code": None}}
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode("utf-8"))
        self.server.requests.append(body)
        self.server.paths.append(self.path)
        self.server.headers_seen.append(
            {key.lower(): value for key, value in self.headers.items()}
        )
        mode = self.server.mode
        if mode == "auth":
            self._json_error(401, "invalid api key sk-secret-from-server")
            return
        if mode == "rate":
            self._json_error(429, "rate limit exceeded")
            return
        if mode == "unavailable":
            self._json_error(503, "upstream unavailable")
            return
        if mode == "disconnect":
            self.close_connection = True
            self.connection.close()
            return
        if mode == "reject_stream_options" and "stream_options" in body:
            self._json_error(400, "stream_options is not supported")
            return
        self._stream(body, mode)

    def _stream(self, body: dict[str, Any], mode: str) -> None:
        model = "deepseek-mock-2026"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        include_usage = bool(
            isinstance(body.get("stream_options"), dict)
            and body["stream_options"].get("include_usage")
        )
        try:
            if mode == "timeout":
                self.wfile.write(_chunk(model=model, content="部分内容").encode("utf-8"))
                self.wfile.flush()
                time.sleep(self.server.delay)
                self.wfile.write(
                    _chunk(model=model, finish_reason="stop").encode("utf-8")
                    + b"data: [DONE]\n\n"
                )
                self.wfile.flush()
                return
            for text in ("你好", "，来自模拟服务"):
                self.wfile.write(_chunk(model=model, content=text).encode("utf-8"))
                self.wfile.flush()
            self.wfile.write(_chunk(model=model, finish_reason="stop").encode("utf-8"))
            if include_usage:
                self.wfile.write(
                    _chunk(
                        model=model,
                        usage={
                            "prompt_tokens": 12,
                            "completion_tokens": 6,
                            "total_tokens": 18,
                        },
                    ).encode("utf-8")
                )
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


def _mock_settings(settings: Settings, base_url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_mode": "production",
        "host": "127.0.0.1",
        "port": 8000,
        "database_url": settings.database_url,
        "frontend_dist": settings.frontend_dist,
        "nlp_model_dir": settings.nlp_model_dir,
        "knowledge_index_dir": settings.knowledge_index_dir,
        "speech_model_dir": settings.speech_model_dir,
        "deepseek_api_key": SECRET,
        "deepseek_model": "deepseek-flash",
        "deepseek_base_url": base_url,
        "deepseek_timeout_seconds": 5.0,
        "railway_api_key": None,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


def test_real_openai_sdk_streaming_records_model_usage_and_context(
    settings: Settings, tmp_path: Path
) -> None:
    server = _MockServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        upgrade_database(settings.database_url)
        app = create_app(_mock_settings(settings, server.base_url))
        with capture_railmind_logs() as logs:
            with TestClient(app) as client:
                conversation_id = create_conversation(client, "真实 SDK 路径")
                posted = post_message(client, conversation_id, "请回答")
                run_id = posted["run_id"]
                response = client.get(f"/api/runs/{run_id}/events")
                assert response.status_code == 200
                events = parse_sse_text(response.text)
                deltas = [
                    event["payload"]["text"]
                    for event in events
                    if event["type"] == "message.delta"
                ]
                assert "".join(deltas) == "你好，来自模拟服务"
                assert terminal_types(events) == ["run.completed"]

                run = client.get(f"/api/runs/{run_id}").json()
                assert run["status"] == "COMPLETED"
                assert run["token_usage"] == {
                    "model": "deepseek-mock-2026",
                    "prompt_tokens": 12,
                    "completion_tokens": 6,
                    "total_tokens": 18,
                }
                items = client.get(
                    f"/api/conversations/{conversation_id}/messages"
                ).json()["items"]
                assert [item["role"] for item in items] == ["user", "assistant"]
                assert items[1]["content"] == "你好，来自模拟服务"

                assert len(server.requests) == 1
                request = server.requests[0]
                assert server.paths[0] == "/chat/completions"
                assert request["model"] == "deepseek-flash"
                assert request["stream"] is True
                assert request["stream_options"] == {"include_usage": True}
                assert set(request) <= {"model", "messages", "stream", "stream_options"}
                assert [item["role"] for item in request["messages"]] == ["system", "user"]
                assert "中文铁路" in request["messages"][0]["content"]
                assert request["messages"][1]["content"] == "请回答"
                assert server.headers_seen[0]["authorization"] == f"Bearer {SECRET}"

                second = post_message(
                    client,
                    conversation_id,
                    "继续",
                    client_message_id="client-2",
                )
                wait_for_run(client, second["run_id"])
                assert len(server.requests) == 2
                second_messages = server.requests[1]["messages"]
                assert [item["role"] for item in second_messages] == [
                    "system",
                    "user",
                    "assistant",
                    "user",
                ]
                assert second_messages[2]["content"] == "你好，来自模拟服务"
                assert second_messages[3]["content"] == "继续"

                assert SECRET not in response.text
                log_text = "\n".join(logs)
                assert SECRET not in log_text
                assert "sk-" not in log_text
                assert "Traceback" not in log_text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_real_openai_sdk_timeout_preserves_partial_content(settings: Settings) -> None:
    server = _MockServer()
    server.mode = "timeout"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        upgrade_database(settings.database_url)
        app = create_app(
            _mock_settings(settings, server.base_url, deepseek_timeout_seconds=0.25)
        )
        with TestClient(app) as client:
            conversation_id = create_conversation(client)
            posted = post_message(client, conversation_id, "超时")
            run_id = posted["run_id"]
            response = client.get(f"/api/runs/{run_id}/events")
            assert response.status_code == 200
            events = parse_sse_text(response.text)
            types = [event["type"] for event in events]
            assert types == [
                "run.started",
                "task.started",
                "message.delta",
                "task.failed",
                "message.completed",
                "run.failed",
            ]
            assert events[-1]["payload"]["error"]["code"] == "DEEPSEEK_TIMEOUT"
            assert events[-1]["payload"]["error"]["retryable"] is True
            run = client.get(f"/api/runs/{run_id}").json()
            assert run["status"] == "FAILED"
            assert run["error_code"] == "DEEPSEEK_TIMEOUT"
            assert run["token_usage"] == {
                "model": "deepseek-mock-2026",
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
            }
            items = client.get(
                f"/api/conversations/{conversation_id}/messages"
            ).json()["items"]
            assert [(item["role"], item["content"], item["status"]) for item in items] == [
                ("user", "超时", "COMPLETED"),
                ("assistant", "部分内容", "FAILED"),
            ]
            assert SECRET not in response.text
            assert "Traceback" not in response.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    ("mode", "expected_code", "retryable"),
    [
        ("auth", "DEEPSEEK_AUTH_ERROR", False),
        ("rate", "DEEPSEEK_RATE_LIMITED", True),
        ("unavailable", "DEEPSEEK_UNAVAILABLE", True),
    ],
)
def test_real_openai_sdk_error_classification_redacts_secrets(
    settings: Settings,
    mode: str,
    expected_code: str,
    retryable: bool,
) -> None:
    server = _MockServer()
    server.mode = mode
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        upgrade_database(settings.database_url)
        app = create_app(_mock_settings(settings, server.base_url))
        with capture_railmind_logs() as logs:
            with TestClient(app) as client:
                conversation_id = create_conversation(client)
                posted = post_message(client, conversation_id, "失败场景")
                run_id = posted["run_id"]
                response = client.get(f"/api/runs/{run_id}/events")
                assert response.status_code == 200
                events = parse_sse_text(response.text)
                assert [event["type"] for event in events] == [
                    "run.started",
                    "task.started",
                    "task.failed",
                    "run.failed",
                ]
                assert terminal_types(events) == ["run.failed"]
                error = events[-1]["payload"]["error"]
                assert error["code"] == expected_code
                assert error["retryable"] is retryable
                assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
                run = client.get(f"/api/runs/{run_id}").json()
                assert run["status"] == "FAILED"
                assert run["error_code"] == expected_code
                assert run["assistant_message_id"] is None
                assert run["token_usage"] is None
                items = client.get(
                    f"/api/conversations/{conversation_id}/messages"
                ).json()["items"]
                assert [(item["role"], item["content"]) for item in items] == [
                    ("user", "失败场景")
                ]
                for text in (response.text, json.dumps(run), "\n".join(logs)):
                    assert SECRET not in text
                    assert "sk-secret-from-server" not in text
                    assert "Traceback" not in text
                    assert ".py" not in text
                assert "invalid api key" not in response.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_stream_options_fallback_records_model_with_null_tokens(settings: Settings) -> None:
    server = _MockServer()
    server.mode = "reject_stream_options"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        upgrade_database(settings.database_url)
        app = create_app(_mock_settings(settings, server.base_url))
        with TestClient(app) as client:
            conversation_id = create_conversation(client)
            posted = post_message(client, conversation_id, "兼容回退")
            run_id = posted["run_id"]
            events = parse_sse_text(client.get(f"/api/runs/{run_id}/events").text)
            assert terminal_types(events) == ["run.completed"]
            assert len(server.requests) == 2
            assert "stream_options" in server.requests[0]
            assert "stream_options" not in server.requests[1]
            run = client.get(f"/api/runs/{run_id}").json()
            assert run["status"] == "COMPLETED"
            assert run["token_usage"] == {
                "model": "deepseek-mock-2026",
                "prompt_tokens": None,
                "completion_tokens": None,
                "total_tokens": None,
            }
            items = client.get(
                f"/api/conversations/{conversation_id}/messages"
            ).json()["items"]
            assert items[1]["content"] == "你好，来自模拟服务"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_connection_failure_maps_to_unavailable(settings: Settings) -> None:
    server = _MockServer()
    server.mode = "disconnect"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        upgrade_database(settings.database_url)
        app = create_app(_mock_settings(settings, server.base_url))
        with TestClient(app) as client:
            conversation_id = create_conversation(client)
            posted = post_message(client, conversation_id, "网络失败")
            run_id = posted["run_id"]
            response = client.get(f"/api/runs/{run_id}/events")
            events = parse_sse_text(response.text)
            assert terminal_types(events) == ["run.failed"]
            assert events[-1]["payload"]["error"]["code"] == "DEEPSEEK_UNAVAILABLE"
            run = client.get(f"/api/runs/{run_id}").json()
            assert run["status"] == "FAILED"
            assert run["error_code"] == "DEEPSEEK_UNAVAILABLE"
            assert run["assistant_message_id"] is None
            assert SECRET not in response.text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
