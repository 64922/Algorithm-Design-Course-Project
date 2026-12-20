from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conversation_api_support import (
    _assert_error,
    _count,
    _create_conversation,
    _parse_timestamp,
)
from fastapi.testclient import TestClient

from app.conversation import service
from app.conversation.models import AgentRun, Message


def test_messages_post_get_and_validation(client: TestClient) -> None:
    conversation = _create_conversation(client)
    conversation_id = conversation["id"]
    empty = client.get(f"/api/conversations/{conversation_id}/messages")
    assert empty.status_code == 200
    assert empty.json() == {"items": []}

    payload = {
        "client_message_id": "client-message-1",
        "content": "周末两个人从武汉去上海，帮我规划行程。",
        "source": "text",
    }
    posted = client.post(f"/api/conversations/{conversation_id}/messages", json=payload)
    assert posted.status_code == 202
    posted_body = posted.json()
    assert set(posted_body) == {"message_id", "run_id", "status"}
    uuid.UUID(posted_body["message_id"])
    uuid.UUID(posted_body["run_id"])
    assert posted_body["status"] == "PENDING"

    messages = client.get(f"/api/conversations/{conversation_id}/messages")
    assert messages.status_code == 200
    items = messages.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert set(item) == {
        "id",
        "role",
        "content",
        "citations",
        "status",
        "feedback",
        "created_at",
    }
    assert item["id"] == posted_body["message_id"]
    assert item["role"] == "user"
    assert item["content"] == payload["content"]
    assert item["citations"] == []
    assert item["status"] == "COMPLETED"
    assert item["feedback"] is None
    _parse_timestamp(item["created_at"])

    detail = client.get(f"/api/conversations/{conversation_id}").json()
    assert detail["title"] == payload["content"]
    assert _parse_timestamp(detail["updated_at"]) == _parse_timestamp(item["created_at"])

    voice = client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={
            "client_message_id": "client-voice-1",
            "content": "第二条语音消息",
            "source": "voice",
        },
    )
    assert voice.status_code == 202

    unknown_conversation = client.post(
        f"/api/conversations/{uuid.uuid4()}/messages", json=payload
    )
    _assert_error(unknown_conversation, 404, "NOT_FOUND")

    invalid_payloads = [
        {"client_message_id": "", "content": "你好", "source": "text"},
        {"client_message_id": "   ", "content": "你好", "source": "text"},
        {"client_message_id": "x" * 129, "content": "你好", "source": "text"},
        {"client_message_id": "ok", "content": "", "source": "text"},
        {"client_message_id": "ok", "content": " \n\t ", "source": "text"},
        {"client_message_id": "ok", "content": "你好", "source": "TEXT"},
        {"client_message_id": "ok", "content": "你好", "source": "audio"},
        {"client_message_id": "ok", "content": "你好"},
        {"client_message_id": "ok", "content": "你好", "source": "text", "extra": True},
        {"content": "你好", "source": "text"},
        {"client_message_id": "ok", "source": "text"},
    ]
    for invalid in invalid_payloads:
        response = client.post(f"/api/conversations/{conversation_id}/messages", json=invalid)
        _assert_error(response, 422, "VALIDATION_ERROR")

    assert len(client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]) == 2


def test_messages_are_ordered_stably_for_same_timestamp(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = datetime(2026, 12, 20, 9, 30, 0, tzinfo=UTC)
    monkeypatch.setattr(service, "utc_now", lambda: fixed)
    conversation = _create_conversation(client, "同时间排序")
    for index in range(4):
        response = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={
                "client_message_id": f"same-time-{index}",
                "content": f"第{index + 1}条消息",
                "source": "text",
            },
        )
        assert response.status_code == 202

    items = client.get(f"/api/conversations/{conversation['id']}/messages").json()["items"]
    assert [item["content"] for item in items] == [
        "第1条消息",
        "第2条消息",
        "第3条消息",
        "第4条消息",
    ]
    assert {_parse_timestamp(item["created_at"]) for item in items} == {fixed}


def test_client_message_id_is_idempotent_and_conflicts_on_different_content(
    client: TestClient, api_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = _create_conversation(client)
    conversation_id = str(conversation["id"])
    payload = {"client_message_id": "same-id", "content": "周末去上海", "source": "text"}
    first = client.post(f"/api/conversations/{conversation_id}/messages", json=payload)
    assert first.status_code == 202
    first_body = first.json()
    detail_after_first = client.get(f"/api/conversations/{conversation_id}").json()

    later = service.utc_now() + timedelta(seconds=30)
    monkeypatch.setattr(service, "utc_now", lambda: later)
    replay = client.post(f"/api/conversations/{conversation_id}/messages", json=payload)
    assert replay.status_code == 202
    replay_body = replay.json()
    # W03 起提交后异步开始执行，首次响应仍为创建时 PENDING；幂等重放复用原执行，
    # 状态反映该执行当前进展（无密钥时后台失败，不新增助手消息）。
    assert first_body["status"] == "PENDING"
    assert replay_body["message_id"] == first_body["message_id"]
    assert replay_body["run_id"] == first_body["run_id"]
    assert replay_body["status"] in {"PENDING", "RUNNING", "FAILED"}
    detail_after_replay = client.get(f"/api/conversations/{conversation_id}").json()
    assert detail_after_replay == detail_after_first
    assert len(client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]) == 1
    assert _count(api_app, Message) == 1
    assert _count(api_app, AgentRun) == 1

    conflict = client.post(
        f"/api/conversations/{conversation_id}/messages",
        json={**payload, "content": "周末去北京"},
        headers={"X-Request-ID": "req-conflict"},
    )
    _assert_error(conflict, 409, "CONFLICT", "req-conflict")
    assert client.get(f"/api/conversations/{conversation_id}").json() == detail_after_first
    assert len(client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]) == 1
    assert _count(api_app, Message) == 1
    assert _count(api_app, AgentRun) == 1

    # 不同会话可以使用相同客户端消息 ID。
    other = _create_conversation(client, "另一个会话")
    other_response = client.post(
        f"/api/conversations/{other['id']}/messages", json=payload
    )
    assert other_response.status_code == 202
    assert other_response.json()["message_id"] != first_body["message_id"]
    assert other_response.json()["run_id"] != first_body["run_id"]
    assert _count(api_app, Message, conversation_id=uuid.UUID(str(other["id"]))) == 1


def test_concurrent_duplicate_message_submission_is_safe(api_app) -> None:
    async def run() -> tuple[str, list[httpx.Response]]:
        transport = httpx.ASGITransport(app=api_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = await client.post("/api/conversations", json={"title": "并发测试"})
            assert created.status_code == 201
            conversation_id = str(created.json()["id"])
            payload = {
                "client_message_id": "concurrent-same-id",
                "content": "并发重复提交",
                "source": "text",
            }
            responses = await asyncio.gather(
                *[
                    client.post(f"/api/conversations/{conversation_id}/messages", json=payload)
                    for _ in range(8)
                ]
            )
            fetch = await client.get(f"/api/conversations/{conversation_id}/messages")
            assert fetch.status_code == 200
            return conversation_id, [*responses, fetch]

    conversation_id, responses = asyncio.run(run())
    posted = responses[:-1]
    fetch = responses[-1]
    assert all(response.status_code == 202 for response in posted), [
        (response.status_code, response.text) for response in posted
    ]
    bodies = [response.json() for response in posted]
    assert len({body["message_id"] for body in bodies}) == 1
    assert len({body["run_id"] for body in bodies}) == 1
    assert len(fetch.json()["items"]) == 1
    conversation_uuid = uuid.UUID(conversation_id)
    assert _count(api_app, Message, conversation_id=conversation_uuid) == 1
    assert _count(api_app, AgentRun, conversation_id=conversation_uuid) == 1


def test_concurrent_same_id_different_content_conflicts_without_duplicates(api_app) -> None:
    async def run() -> tuple[str, list[httpx.Response]]:
        transport = httpx.ASGITransport(app=api_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = await client.post("/api/conversations", json={"title": "并发冲突"})
            assert created.status_code == 201
            conversation_id = str(created.json()["id"])
            payloads = [
                {
                    "client_message_id": "concurrent-conflict-id",
                    "content": f"内容版本{index}",
                    "source": "text",
                }
                for index in range(2)
            ]
            responses = await asyncio.gather(
                *[
                    client.post(
                        f"/api/conversations/{conversation_id}/messages", json=payload
                    )
                    for payload in payloads
                ]
            )
            return conversation_id, responses

    conversation_id, responses = asyncio.run(run())
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [202, 409]
    conversation_uuid = uuid.UUID(conversation_id)
    assert _count(api_app, Message, conversation_id=conversation_uuid) == 1
    assert _count(api_app, AgentRun, conversation_id=conversation_uuid) == 1
    conflict = next(response for response in responses if response.status_code == 409)
    _assert_error(conflict, 409, "CONFLICT")
