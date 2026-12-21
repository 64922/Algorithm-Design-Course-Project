from __future__ import annotations

import uuid
from typing import Any

from run_support import (
    ControlledModel,
    app_with_model,
    create_conversation,
    post_message,
    wait_for_run,
)

from app.core.config import Settings


def _branches(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}/branches")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _post_version(
    client: Any,
    conversation_id: str,
    message_id: str,
    *,
    client_message_id: str,
    action: str,
    content: str | None = None,
    source: str = "text",
    canvas: dict[str, Any] | None = None,
) -> Any:
    payload: dict[str, Any] = {
        "client_message_id": client_message_id,
        "action": action,
        "source": source,
    }
    if content is not None:
        payload["content"] = content
    if canvas is not None:
        payload["canvas"] = canvas
    return client.post(
        f"/api/conversations/{conversation_id}/messages/{message_id}/versions",
        json=payload,
    )


def test_edit_regenerate_versions_keep_followups_canvas_and_branch_context(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[
            ["第一版回答"],
            ["追问回答"],
            ["改后回答"],
            ["新追问回答"],
            ["重新生成回答"],
        ]
    )
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client, "分支版本")
        first = post_message(
            client, conversation_id, "第一问", client_message_id="v1"
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        second = post_message(
            client, conversation_id, "追问", client_message_id="v2"
        )
        assert wait_for_run(client, second["run_id"])["status"] == "COMPLETED"

        initial = _branches(client, conversation_id)["items"]
        assert len(initial) == 2
        assert initial[0]["turn_id"] == first["message_id"]
        assert initial[0]["version_position"] == 0
        assert initial[0]["version_count"] == 1
        assert initial[0]["user_message_id"] == first["message_id"]
        assert initial[0]["question"] == "第一问"
        assert initial[0]["answer"] == "第一版回答"
        assert initial[0]["feedback"] is None
        assert initial[0]["canvas"] is None
        assert initial[1]["question"] == "追问"
        assert initial[1]["answer"] == "追问回答"

        edit_canvas = {"plan_id": "plan-a", "revision": 2, "mode": 1}
        edited = _post_version(
            client,
            conversation_id,
            first["message_id"],
            client_message_id="e1",
            action="EDIT",
            content="改后的第一问",
            canvas=edit_canvas,
        )
        assert edited.status_code == 202, edited.text
        edited_body = edited.json()
        assert set(edited_body) == {
            "message_id",
            "run_id",
            "status",
            "turn_id",
            "version_position",
            "version_count",
        }
        assert edited_body["status"] == "PENDING"
        assert edited_body["message_id"] != first["message_id"]
        assert edited_body["turn_id"] == first["message_id"]
        assert edited_body["version_position"] == 1
        assert edited_body["version_count"] == 2
        assert wait_for_run(client, edited_body["run_id"])["status"] == "COMPLETED"

        # 新版本只按分支前缀构建上下文，不携带被归档的旧追问。
        assert len(model.calls) == 3
        edit_context = [(item.role, item.content) for item in model.calls[2]]
        assert edit_context[0][0] == "system"
        assert edit_context[1:] == [("user", "改后的第一问")]

        edited_view = _branches(client, conversation_id)["items"]
        assert len(edited_view) == 1
        assert edited_view[0]["question"] == "改后的第一问"
        assert edited_view[0]["answer"] == "改后回答"
        assert edited_view[0]["version_position"] == 1
        assert edited_view[0]["version_count"] == 2
        assert edited_view[0]["canvas"] == edit_canvas

        follow_canvas = {"plan_id": "plan-b", "revision": 3, "mode": 1}
        follow = client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={
                "client_message_id": "v3",
                "content": "新追问",
                "source": "text",
                "canvas": follow_canvas,
            },
        )
        assert follow.status_code == 202, follow.text
        assert follow.json()["status"] == "PENDING"
        assert wait_for_run(client, follow.json()["run_id"])["status"] == "COMPLETED"
        follow_context = [(item.role, item.content) for item in model.calls[3]]
        assert follow_context[1:] == [
            ("user", "改后的第一问"),
            ("assistant", "改后回答"),
            ("user", "新追问"),
        ]
        new_branch = _branches(client, conversation_id)["items"]
        assert [item["question"] for item in new_branch] == ["改后的第一问", "新追问"]
        assert [item["answer"] for item in new_branch] == ["改后回答", "新追问回答"]
        assert new_branch[1]["canvas"] == follow_canvas

        messages_before = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        detail_before = client.get(f"/api/conversations/{conversation_id}").json()
        model_calls_before = len(model.calls)
        selected_canvas = {"plan_id": "plan-current", "revision": 9, "mode": 1}
        switched = client.post(
            f"/api/conversations/{conversation_id}/branches/select",
            json={
                "turn_id": first["message_id"],
                "version_position": 0,
                "canvas": selected_canvas,
            },
        )
        assert switched.status_code == 200, switched.text
        old_branch = switched.json()["items"]
        assert [item["question"] for item in old_branch] == ["第一问", "追问"]
        assert [item["answer"] for item in old_branch] == ["第一版回答", "追问回答"]
        assert old_branch[0]["version_position"] == 0
        assert old_branch[0]["version_count"] == 2
        assert old_branch[0]["canvas"] == edit_canvas

        # 切换旧版本只恢复视图：不新增消息、执行或模型调用，也不改业务引用。
        assert (
            client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
            == messages_before
        )
        assert len(model.calls) == model_calls_before
        detail_after = client.get(f"/api/conversations/{conversation_id}").json()
        assert detail_after["state"]["revision"] == detail_before["state"]["revision"]
        assert detail_after["state"]["slots"] == detail_before["state"]["slots"]
        assert detail_after["state"]["result_refs"] == detail_before["state"]["result_refs"]
        assert detail_after["state"]["summary"] == detail_before["state"]["summary"]
        branches_focus = detail_after["state"]["focus"]["conversation_branches"]
        assert branches_focus["schema"] == 1
        assert detail_before["state"]["focus"].get(
            "working_memory"
        ) == detail_after["state"]["focus"].get("working_memory")

        # 切回新版本时，刚才离开的新版本保留最新画布快照。
        back = client.post(
            f"/api/conversations/{conversation_id}/branches/select",
            json={"turn_id": first["message_id"], "version_position": 1},
        )
        assert back.status_code == 200, back.text
        new_again = back.json()["items"]
        assert [item["question"] for item in new_again] == ["改后的第一问", "新追问"]
        assert new_again[0]["canvas"] == selected_canvas
        assert new_again[1]["canvas"] == follow_canvas

        # 在新版本上重新生成：独立新版本，不带走新版本的后续追问。
        regen_canvas = {"plan_id": "plan-r", "revision": 1, "mode": 1}
        regenerated = _post_version(
            client,
            conversation_id,
            edited_body["message_id"],
            client_message_id="r1",
            action="REGENERATE",
            canvas=regen_canvas,
        )
        assert regenerated.status_code == 202, regenerated.text
        regen_body = regenerated.json()
        assert regen_body["turn_id"] == first["message_id"]
        assert regen_body["version_position"] == 2
        assert regen_body["version_count"] == 3
        assert wait_for_run(client, regen_body["run_id"])["status"] == "COMPLETED"
        regen_context = [(item.role, item.content) for item in model.calls[4]]
        assert regen_context[1:] == [("user", "改后的第一问")]
        final_view = _branches(client, conversation_id)["items"]
        assert len(final_view) == 1
        assert final_view[0]["answer"] == "重新生成回答"
        assert final_view[0]["version_position"] == 2
        assert final_view[0]["version_count"] == 3
        assert final_view[0]["canvas"] == regen_canvas

        # 陈旧/隐藏分支上的消息不能作为版本目标。
        hidden = client.post(
            f"/api/conversations/{conversation_id}/messages/{follow.json()['message_id']}"
            "/versions",
            json={
                "client_message_id": "hidden-1",
                "action": "RETRY",
                "source": "text",
            },
        )
        assert hidden.status_code == 409
        assert hidden.json()["error"]["code"] == "CONFLICT"

        # 版本端点幂等：同 ID 同内容复用原执行；不同内容冲突。
        replay = _post_version(
            client,
            conversation_id,
            edited_body["message_id"],
            client_message_id="r1",
            action="REGENERATE",
            canvas=regen_canvas,
        )
        assert replay.status_code == 202, replay.text
        assert replay.json()["message_id"] == regen_body["message_id"]
        assert replay.json()["run_id"] == regen_body["run_id"]
        assert replay.json()["version_position"] == 2
        assert replay.json()["version_count"] == 3
        assert len(model.calls) == 5
        conflict = _post_version(
            client,
            conversation_id,
            first["message_id"],
            client_message_id="r1",
            action="EDIT",
            content="不同内容",
        )
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "CONFLICT"


def test_version_and_select_validation_errors(settings: Settings) -> None:
    model = ControlledModel(answers=[["回答"]])
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client)
        first = post_message(client, conversation_id, "问题", client_message_id="q1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        assistant_id = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"][1]["id"]
        missing_id = uuid.uuid4()

        for message_id, payload, status in (
            (
                missing_id,
                {
                    "client_message_id": "x1",
                    "action": "EDIT",
                    "content": "改",
                    "source": "text",
                },
                404,
            ),
            (
                assistant_id,
                {
                    "client_message_id": "x2",
                    "action": "EDIT",
                    "content": "改",
                    "source": "text",
                },
                404,
            ),
            (
                first["message_id"],
                {
                    "client_message_id": "x3",
                    "action": "EDIT",
                    "source": "text",
                },
                422,
            ),
            (
                first["message_id"],
                {
                    "client_message_id": "x4",
                    "action": "EDIT",
                    "content": "   ",
                    "source": "text",
                },
                422,
            ),
            (
                first["message_id"],
                {
                    "client_message_id": "x5",
                    "action": "UNKNOWN",
                    "source": "text",
                },
                422,
            ),
            (
                first["message_id"],
                {
                    "client_message_id": "x6",
                    "action": "EDIT",
                    "content": "改",
                    "source": "text",
                    "canvas": {"blob": "x" * 70000},
                },
                422,
            ),
        ):
            response = _post_version(
                client,
                conversation_id,
                message_id,
                client_message_id=payload["client_message_id"],
                action=payload["action"],
                content=payload.get("content"),
                source=payload.get("source", "text"),
                canvas=payload.get("canvas"),
            )
            assert response.status_code == status, response.text
            assert response.json()["error"]["code"] in {
                "NOT_FOUND",
                "VALIDATION_ERROR",
            }

        for body, status in (
            ({"turn_id": str(missing_id), "version_position": 0}, 409),
            ({"turn_id": first["message_id"], "version_position": 1}, 422),
            ({"turn_id": first["message_id"], "version_position": -1}, 422),
        ):
            response = client.post(
                f"/api/conversations/{conversation_id}/branches/select", json=body
            )
            assert response.status_code == status, response.text
            assert response.json()["error"]["code"] in {"CONFLICT", "VALIDATION_ERROR"}
        assert client.get(
            f"/api/conversations/{uuid.uuid4()}/branches"
        ).status_code == 404
