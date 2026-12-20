from __future__ import annotations

from fastapi.testclient import TestClient
from run_support import (
    ControlledModel,
    app_with_model,
    capture_railmind_logs,
    create_conversation,
    parse_sse_text,
    post_message,
    read_all_events,
    terminal_types,
)

from app.agent.errors import error_for
from app.agent.model import DeepSeekChatModel
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app


def _assert_redacted(text: str, settings: Settings) -> None:
    lowered = text.lower()
    for forbidden in (
        "traceback",
        ".py",
        "sqlite",
        "c:\\",
        "d:\\",
        "sk-",
        "authorization",
    ):
        assert forbidden not in lowered, forbidden
    assert str(settings.sqlite_path) not in text


def _assert_chinese_message(message: str) -> None:
    assert any("\u4e00" <= char <= "\u9fff" for char in message)


def test_missing_key_fails_diagnosably_without_assistant_or_usage(settings) -> None:
    assert settings.deepseek_api_key is None
    upgrade_database(settings.database_url)
    app = create_app(settings, chat_model=DeepSeekChatModel(settings))
    with TestClient(app) as client:
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "缺少配置")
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
        task_failed = events[2]["payload"]
        assert task_failed["task_id"] == "answer_generation"
        assert task_failed["tool"] == "deepseek_chat"
        assert task_failed["display_text"] == "生成回复"
        assert task_failed["error"]["code"] == "DEEPSEEK_NOT_CONFIGURED"
        assert task_failed["error"]["retryable"] is False
        _assert_chinese_message(task_failed["error"]["message"])
        assert events[-1]["payload"]["error"] == task_failed["error"]
        assert events[-1]["payload"]["status"] == "FAILED"

        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "FAILED"
        assert run["error_code"] == "DEEPSEEK_NOT_CONFIGURED"
        assert run["assistant_message_id"] is None
        assert run["result"] is None
        assert run["token_usage"] is None
        assert run["finished_at"] is not None
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [("user", "缺少配置")]
        _assert_redacted(response.text, settings)
        _assert_redacted(str(run), settings)
        assert str(settings.deepseek_api_key) not in response.text


def test_timeout_with_partial_content_persists_partial_and_null_tokens(settings) -> None:
    model = ControlledModel(
        chunks=["已经生成的部分"],
        error_after=error_for("DEEPSEEK_TIMEOUT"),
        model_name="deepseek-mock-timeout",
    )
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "超时问题")
        run_id = posted["run_id"]
        response = client.get(f"/api/runs/{run_id}/events")
        assert response.status_code == 200
        events = parse_sse_text(response.text)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "message.delta",
            "task.failed",
            "message.completed",
            "run.failed",
        ]
        assert terminal_types(events) == ["run.failed"]
        delta = events[2]["payload"]
        assert delta["text"] == "已经生成的部分"
        failed = events[3]["payload"]["error"]
        assert failed["code"] == "DEEPSEEK_TIMEOUT"
        assert failed["retryable"] is True
        _assert_chinese_message(failed["message"])
        completed = events[4]["payload"]
        assert completed["message_id"] == delta["message_id"]
        assert completed["status"] == "FAILED"
        assert completed["citations"] == []
        assert events[5]["payload"]["error"] == failed

        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "FAILED"
        assert run["error_code"] == "DEEPSEEK_TIMEOUT"
        assert run["assistant_message_id"] == delta["message_id"]
        assert run["result"] == {"message_id": delta["message_id"], "citations": []}
        assert run["token_usage"] == {
            "model": "deepseek-mock-timeout",
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"], item["status"]) for item in items] == [
            ("user", "超时问题", "COMPLETED"),
            ("assistant", "已经生成的部分", "FAILED"),
        ]
        _assert_redacted(response.text, settings)


def test_failure_without_partial_content_creates_no_assistant_message(settings) -> None:
    model = ControlledModel(
        chunks=[],
        error_after=error_for("DEEPSEEK_UNAVAILABLE"),
        model_name="deepseek-mock-unavailable",
    )
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        posted = post_message(client, conversation_id, "立即失败")
        run_id = posted["run_id"]
        events = read_all_events(client, run_id)
        assert [event["type"] for event in events] == [
            "run.started",
            "task.started",
            "task.failed",
            "run.failed",
        ]
        assert terminal_types(events) == ["run.failed"]
        assert events[2]["payload"]["error"]["code"] == "DEEPSEEK_UNAVAILABLE"
        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "FAILED"
        assert run["error_code"] == "DEEPSEEK_UNAVAILABLE"
        assert run["assistant_message_id"] is None
        assert run["result"] is None
        assert run["token_usage"] is None
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        assert [(item["role"], item["content"]) for item in items] == [("user", "立即失败")]


def test_unexpected_exception_is_sanitized_in_events_and_logs(settings) -> None:
    secret = "sk-super-secret-value-123"
    model = ControlledModel(
        chunks=[],
        exception_after=RuntimeError(f"{secret} C:\\private\\app.py traceback"),
    )
    with capture_railmind_logs() as logs:
        with app_with_model(settings, model) as (_app, client):
            conversation_id = create_conversation(client)
            posted = post_message(client, conversation_id, "异常脱敏")
            run_id = posted["run_id"]
            response = client.get(f"/api/runs/{run_id}/events")
            assert response.status_code == 200
            events = parse_sse_text(response.text)
            error = events[-1]["payload"]["error"]
            assert error["code"] == "DEEPSEEK_UNAVAILABLE"
            _assert_chinese_message(error["message"])
            assert terminal_types(events) == ["run.failed"]
            assert secret not in response.text
            assert "private" not in response.text.lower()
            _assert_redacted(response.text, settings)

            log_text = "\n".join(logs)
            assert secret not in log_text
            assert "private" not in log_text.lower()
            assert "traceback" not in log_text.lower()
            assert "sk-super" not in log_text
            assert "RuntimeError" in log_text
            assert run_id in log_text
