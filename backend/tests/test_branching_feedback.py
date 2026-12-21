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


def _feedback(client: Any, conversation_id: str, message_id: str, value: Any) -> Any:
    return client.patch(
        f"/api/conversations/{conversation_id}/messages/{message_id}/feedback",
        json={"value": value},
    )


def test_feedback_persists_per_version_message_and_validates(settings: Settings) -> None:
    model = ControlledModel(answers=[["第一版回答"], ["第二版回答"]])
    with app_with_model(settings, model) as (_app, client):
        conversation_id = create_conversation(client, "反馈归属版本")
        first = post_message(client, conversation_id, "问题", client_message_id="f1")
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        messages = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        old_assistant = messages[1]["id"]

        saved = _feedback(client, conversation_id, old_assistant, "UP")
        assert saved.status_code == 200, saved.text
        saved_body = saved.json()
        assert set(saved_body) == {
            "id",
            "role",
            "content",
            "citations",
            "status",
            "feedback",
            "created_at",
        }
        assert saved_body["id"] == old_assistant
        assert saved_body["feedback"] == "UP"
        assert _feedback(client, conversation_id, old_assistant, "UP").json()[
            "feedback"
        ] == "UP"
        assert _feedback(client, conversation_id, old_assistant, "DOWN").json()[
            "feedback"
        ] == "DOWN"
        assert _feedback(client, conversation_id, old_assistant, None).json()[
            "feedback"
        ] is None
        assert _feedback(client, conversation_id, old_assistant, "UP").json()[
            "feedback"
        ] == "UP"

        edited = client.post(
            f"/api/conversations/{conversation_id}/messages/{first['message_id']}/versions",
            json={
                "client_message_id": "f2",
                "action": "REGENERATE",
                "source": "text",
            },
        )
        assert edited.status_code == 202, edited.text
        assert wait_for_run(client, edited.json()["run_id"])["status"] == "COMPLETED"
        view = client.get(f"/api/conversations/{conversation_id}/branches").json()["items"]
        new_assistant = view[0]["assistant_message_id"]
        assert new_assistant != old_assistant
        assert view[0]["feedback"] is None
        assert _feedback(client, conversation_id, new_assistant, "DOWN").status_code == 200

        switched = client.post(
            f"/api/conversations/{conversation_id}/branches/select",
            json={"turn_id": first["message_id"], "version_position": 0},
        )
        assert switched.status_code == 200, switched.text
        old_view = switched.json()["items"]
        assert old_view[0]["assistant_message_id"] == old_assistant
        assert old_view[0]["feedback"] == "UP"

        switched_new = client.post(
            f"/api/conversations/{conversation_id}/branches/select",
            json={"turn_id": first["message_id"], "version_position": 1},
        )
        assert switched_new.json()["items"][0]["feedback"] == "DOWN"

        items = client.get(f"/api/conversations/{conversation_id}/messages").json()[
            "items"
        ]
        by_id = {item["id"]: item for item in items}
        assert by_id[old_assistant]["feedback"] == "UP"
        assert by_id[new_assistant]["feedback"] == "DOWN"

        user_rejected = _feedback(client, conversation_id, first["message_id"], "UP")
        assert user_rejected.status_code == 422
        assert user_rejected.json()["error"]["code"] == "VALIDATION_ERROR"
        invalid_value = _feedback(client, conversation_id, old_assistant, "MAYBE")
        assert invalid_value.status_code == 422
        missing = _feedback(client, conversation_id, str(uuid.uuid4()), "UP")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "NOT_FOUND"
        missing_conversation = _feedback(
            client, str(uuid.uuid4()), old_assistant, "UP"
        )
        assert missing_conversation.status_code == 404
