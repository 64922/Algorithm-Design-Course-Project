from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from conversation_api_support import (
    _assert_error,
    _count,
    _create_conversation,
    _parse_timestamp,
)
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.conversation import service
from app.conversation.models import AgentRun, Conversation, ConversationState, Message
from app.conversation.state import read_conversation_state, update_conversation_state
from app.core.config import Settings


def test_empty_list_unknown_ids_and_invalid_uuid_errors(client: TestClient) -> None:
    listed = client.get("/api/conversations")
    assert listed.status_code == 200
    assert listed.json() == {"items": []}

    searched = client.get("/api/conversations", params={"q": "不存在"})
    assert searched.status_code == 200
    assert searched.json() == {"items": []}

    missing_id = uuid.uuid4()
    for method, path, kwargs in (
        ("GET", f"/api/conversations/{missing_id}", {}),
        ("PATCH", f"/api/conversations/{missing_id}", {"json": {"title": "新标题"}}),
        ("DELETE", f"/api/conversations/{missing_id}", {}),
        ("GET", f"/api/conversations/{missing_id}/messages", {}),
        (
            "POST",
            f"/api/conversations/{missing_id}/messages",
            {"json": {"client_message_id": "c-1", "content": "你好", "source": "text"}},
        ),
    ):
        response = client.request(method, path, headers={"X-Request-ID": "req-missing"}, **kwargs)
        _assert_error(response, 404, "NOT_FOUND", "req-missing")

    invalid_uuid = client.get("/api/conversations/not-a-uuid")
    _assert_error(invalid_uuid, 422, "VALIDATION_ERROR")
    assert invalid_uuid.json()["error"]["message"] == "请求参数不合法"
    assert "conversation_id" not in invalid_uuid.json()["error"]["message"]


def test_conversation_create_detail_rename_and_validation(
    client: TestClient, api_app
) -> None:
    created = client.post("/api/conversations", json={})
    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"id", "title", "created_at", "updated_at"}
    conversation_id = uuid.UUID(body["id"])
    assert body["title"] is None
    created_at = _parse_timestamp(body["created_at"])
    updated_at = _parse_timestamp(body["updated_at"])
    assert created_at == updated_at

    with api_app.state.database.session() as session:
        state = read_conversation_state(session, conversation_id)
        assert state is not None
        assert state.focus == {}
        assert state.slots == {}
        assert state.summary is None
        assert state.result_refs == []
        assert state.revision == 1

    titled = client.post("/api/conversations", json={"title": "  武汉至上海周末  "})
    assert titled.status_code == 201
    assert titled.json()["title"] == "武汉至上海周末"

    blank = client.post("/api/conversations", json={"title": "   "})
    assert blank.status_code == 201
    assert blank.json()["title"] is None

    unknown_field = client.post("/api/conversations", json={"title": "合法", "name": "多余"})
    _assert_error(unknown_field, 422, "VALIDATION_ERROR")
    assert unknown_field.json()["error"]["message"] == "请求参数不合法"
    assert "name" not in unknown_field.json()["error"]["message"]

    too_long = client.post("/api/conversations", json={"title": "长" * 201})
    _assert_error(too_long, 422, "VALIDATION_ERROR")

    detail = client.get(f"/api/conversations/{conversation_id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert set(detail_body) == {"id", "title", "created_at", "updated_at", "state"}
    assert {key: detail_body[key] for key in body} == body
    assert detail_body["state"] == {
        "focus": {},
        "slots": {},
        "summary": None,
        "result_refs": [],
        "revision": 1,
    }

    renamed = client.patch(
        f"/api/conversations/{conversation_id}",
        json={"title": "  新标题  "},
        headers={"X-Request-ID": "req-rename"},
    )
    assert renamed.status_code == 200
    renamed_body = renamed.json()
    assert renamed_body["id"] == str(conversation_id)
    assert renamed_body["title"] == "新标题"
    assert _parse_timestamp(renamed_body["updated_at"]) >= updated_at

    for invalid_payload in (
        {"title": ""},
        {"title": "   "},
        {"title": "长" * 201},
        {"title": "合法", "extra": 1},
        {},
    ):
        response = client.patch(f"/api/conversations/{conversation_id}", json=invalid_payload)
        _assert_error(response, 422, "VALIDATION_ERROR")

    still = client.get(f"/api/conversations/{conversation_id}").json()
    assert still["title"] == "新标题"


def test_conversation_list_orders_by_updated_at_and_searches_chinese_and_special_chars(
    client: TestClient, api_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = datetime(2026, 12, 20, 8, 0, 0, tzinfo=UTC)
    times = iter(
        [
            base,
            base + timedelta(seconds=1),
            base + timedelta(seconds=2),
            base + timedelta(seconds=3),
            base + timedelta(seconds=4),
        ]
    )
    monkeypatch.setattr(service, "utc_now", lambda: next(times))

    first = _create_conversation(client, "武汉周末旅行")
    second = _create_conversation(client, "100% 学生票")
    third = _create_conversation(client, "a_b 行程")
    fourth = _create_conversation(client, "back\\slash 路线")
    fifth = _create_conversation(client, "上海—武汉")

    listed = client.get("/api/conversations")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [
        fifth["id"],
        fourth["id"],
        third["id"],
        second["id"],
        first["id"],
    ]
    assert all(
        set(item) == {"id", "title", "created_at", "updated_at"}
        for item in listed.json()["items"]
    )

    expected_queries = {
        "武汉": [fifth["id"], first["id"]],
        "周末": [first["id"]],
        "%": [second["id"]],
        "_": [third["id"]],
        "\\": [fourth["id"]],
        "不存在": [],
        "": [fifth["id"], fourth["id"], third["id"], second["id"], first["id"]],
        "   ": [fifth["id"], fourth["id"], third["id"], second["id"], first["id"]],
    }
    for query, expected in expected_queries.items():
        response = client.get("/api/conversations", params={"q": query})
        assert response.status_code == 200
        assert [item["id"] for item in response.json()["items"]] == expected, query

    # 更新时间相同也必须保持确定顺序。
    with api_app.state.database.engine.begin() as connection:
        connection.execute(text("UPDATE conversations SET updated_at = :value"), {"value": base})
    first_order = [item["id"] for item in client.get("/api/conversations").json()["items"]]
    second_order = [item["id"] for item in client.get("/api/conversations").json()["items"]]
    assert first_order == second_order
    assert len(first_order) == 5


def test_delete_conversation_returns_204_and_cleans_only_private_data(
    client: TestClient, api_app, settings: Settings
) -> None:
    first = _create_conversation(client, "待删除")
    second = _create_conversation(client, "保留会话")
    first_id = uuid.UUID(str(first["id"]))
    second_id = uuid.UUID(str(second["id"]))
    with api_app.state.database.session() as session:
        update_conversation_state(
            session, first_id, focus={"view": "first"}, slots={"origin": "武汉"}
        )
        update_conversation_state(
            session, second_id, focus={"view": "second"}, slots={"origin": "北京"}
        )
    for conversation, client_id in ((first, "first-msg"), (second, "second-msg")):
        response = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"client_message_id": client_id, "content": "你好", "source": "text"},
        )
        assert response.status_code == 202

    deleted = client.delete(
        f"/api/conversations/{first['id']}", headers={"X-Request-ID": "req-del"}
    )
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert deleted.headers.get("x-request-id") == "req-del"

    _assert_error(client.get(f"/api/conversations/{first['id']}"), 404, "NOT_FOUND")
    assert _count(api_app, Message, conversation_id=first_id) == 0
    assert _count(api_app, ConversationState, conversation_id=first_id) == 0
    assert _count(api_app, AgentRun, conversation_id=first_id) == 0
    assert _count(api_app, Conversation, id=first_id) == 0

    assert _count(api_app, Message, conversation_id=second_id) == 1
    assert _count(api_app, ConversationState, conversation_id=second_id) == 1
    assert _count(api_app, AgentRun, conversation_id=second_id) == 1
    remaining = client.get(f"/api/conversations/{second['id']}")
    assert remaining.status_code == 200
    assert remaining.json()["title"] == "保留会话"
    remaining_messages = client.get(f"/api/conversations/{second['id']}/messages").json()
    assert [item["content"] for item in remaining_messages["items"]] == ["你好"]
    assert settings.database_url.startswith("sqlite:///")


def test_auto_title_rules_and_updated_at_ordering(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = datetime(2026, 12, 20, 10, 0, 0, tzinfo=UTC)
    now = [base]
    monkeypatch.setattr(service, "utc_now", lambda: now[0])

    explicit = _create_conversation(client, "已有标题")
    explicit_id = explicit["id"]
    response = client.post(
        f"/api/conversations/{explicit_id}/messages",
        json={"client_message_id": "m1", "content": "第一条消息", "source": "text"},
    )
    assert response.status_code == 202
    assert client.get(f"/api/conversations/{explicit_id}").json()["title"] == "已有标题"

    auto = _create_conversation(client)
    auto_id = auto["id"]
    content = "  周末   两个人从武汉去上海   \n 途经南京，顺便问一下学生票优惠区间怎么核验？  "
    response = client.post(
        f"/api/conversations/{auto_id}/messages",
        json={"client_message_id": "m1", "content": content, "source": "text"},
    )
    assert response.status_code == 202
    expected_title = " ".join(content.split())[:23] + "…"
    assert len(expected_title) == 24
    auto_detail = client.get(f"/api/conversations/{auto_id}").json()
    assert auto_detail["title"] == expected_title

    short = _create_conversation(client)
    now[0] = base + timedelta(seconds=5)
    client.post(
        f"/api/conversations/{short['id']}/messages",
        json={"client_message_id": "m1", "content": "学生票怎么买？", "source": "text"},
    )
    assert client.get(f"/api/conversations/{short['id']}").json()["title"] == "学生票怎么买？"

    # 后续消息不覆盖自动标题，但会更新会话更新时间。
    now[0] = base + timedelta(seconds=10)
    after_first = client.get(f"/api/conversations/{auto_id}").json()
    second = client.post(
        f"/api/conversations/{auto_id}/messages",
        json={"client_message_id": "m2", "content": "那毕业生呢？", "source": "text"},
    )
    assert second.status_code == 202
    after_second = client.get(f"/api/conversations/{auto_id}").json()
    assert after_second["title"] == expected_title
    assert _parse_timestamp(after_second["updated_at"]) > _parse_timestamp(
        after_first["updated_at"]
    )

    ordered = client.get("/api/conversations").json()["items"]
    assert [item["id"] for item in ordered] == [auto_id, short["id"], explicit_id]

    now[0] = base + timedelta(seconds=20)
    renamed = client.patch(f"/api/conversations/{explicit_id}", json={"title": "重命名置顶"})
    assert renamed.status_code == 200
    ordered = client.get("/api/conversations").json()["items"]
    assert [item["id"] for item in ordered] == [explicit_id, auto_id, short["id"]]


def test_conversation_detail_state_is_read_only_isolated_and_removed_with_conversation(
    client: TestClient, api_app
) -> None:
    first = _create_conversation(client, "会话 A")
    second = _create_conversation(client, "会话 B")
    first_id = uuid.UUID(str(first["id"]))
    second_id = uuid.UUID(str(second["id"]))

    def state_of(conversation_id: str) -> dict[str, object]:
        response = client.get(f"/api/conversations/{conversation_id}")
        assert response.status_code == 200
        state = response.json()["state"]
        assert set(state) == {"focus", "slots", "summary", "result_refs", "revision"}
        return state

    assert state_of(first["id"]) == {
        "focus": {},
        "slots": {},
        "summary": None,
        "result_refs": [],
        "revision": 1,
    }
    with api_app.state.database.session() as session:
        updated = update_conversation_state(
            session,
            first_id,
            focus={"active_plan_id": "plan-a"},
            slots={"origin": "武汉", "destination": "上海"},
            summary="会话 A 的独立摘要",
            result_refs=[{"kind": "plan", "id": "plan-a"}],
        )
        assert updated.revision == 2

    assert state_of(first["id"]) == {
        "focus": {"active_plan_id": "plan-a"},
        "slots": {"origin": "武汉", "destination": "上海"},
        "summary": "会话 A 的独立摘要",
        "result_refs": [{"kind": "plan", "id": "plan-a"}],
        "revision": 2,
    }
    assert state_of(second["id"]) == {
        "focus": {},
        "slots": {},
        "summary": None,
        "result_refs": [],
        "revision": 1,
    }
    fresh = _create_conversation(client)
    assert state_of(fresh["id"]) == {
        "focus": {},
        "slots": {},
        "summary": None,
        "result_refs": [],
        "revision": 1,
    }
    renamed = client.patch(
        f"/api/conversations/{first['id']}", json={"title": "会话 A 改名"}
    )
    assert renamed.status_code == 200
    assert state_of(first["id"])["summary"] == "会话 A 的独立摘要"

    assert client.delete(f"/api/conversations/{first['id']}").status_code == 204
    _assert_error(client.get(f"/api/conversations/{first['id']}"), 404, "NOT_FOUND")
    assert _count(api_app, ConversationState, conversation_id=first_id) == 0
    assert state_of(second["id"])["revision"] == 1
    assert _count(api_app, ConversationState, conversation_id=second_id) == 1
