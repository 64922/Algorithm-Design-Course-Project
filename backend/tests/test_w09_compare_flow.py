from __future__ import annotations

import uuid
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from tools_api_support import app_with_tools

from app.core.config import Settings

PLAN_TEXT = (
    "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算2000元"
)


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _messages(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _branches(client: Any, conversation_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/api/conversations/{conversation_id}/branches")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _events_of(events: list[dict[str, Any]], event_type: str) -> list[dict[str, Any]]:
    return [event for event in events if event["type"] == event_type]


def _tool_names(events: list[dict[str, Any]]) -> list[str]:
    return [
        str(event["payload"].get("tool"))
        for event in events
        if event["type"].startswith("task.")
        and isinstance(event.get("payload"), dict)
    ]


def _leg_trains(plan: dict[str, Any]) -> list[list[str]]:
    segments = sorted(plan["segments"], key=lambda item: item["position"])
    return [
        [
            leg["service_snapshot"]["train_number"]
            for leg in sorted(segment["legs"], key=lambda item: item["position"])
        ]
        for segment in segments
    ]


def test_natural_language_compare_recommend_combo_adopt_and_fuzzy_clarify(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[
            ["已规划两人往返"],
            ["已比较"],
            ["已推荐经济"],
            ["已组合"],
            ["已采用"],
            ["已澄清"],
            ["已推荐"],
        ]
    )
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "对比联动")
        first = post_message(
            client,
            conversation_id,
            PLAN_TEXT,
            client_message_id="w09-plan",
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _state(client, conversation_id)
        plan_id = state1["focus"]["active_plan"]["trip_id"]
        assert state1["focus"]["active_plan"]["revision"] == 1
        canvas1 = state1["focus"]["last_canvas"]
        comparison1 = canvas1["comparison"]
        assert comparison1["plan_id"] == plan_id
        assert comparison1["revision"] == 1
        assert len(comparison1["options"]) == 3
        assert comparison1["adoptable"] is True
        snapshot_sets = state1["focus"]["planning_result_sets"]
        assert len(snapshot_sets) == 1
        first_set_id = canvas1["result_set_id"]
        assert first_set_id in snapshot_sets
        options = comparison1["options"]
        option1_trains = [
            [leg["train_number"] for leg in segment["legs"]]
            for segment in sorted(options[0]["segments"], key=lambda item: item["position"])
        ]
        option2_trains = [
            [leg["train_number"] for leg in segment["legs"]]
            for segment in sorted(options[1]["segments"], key=lambda item: item["position"])
        ]
        assert option1_trains != option2_trains

        compared = post_message(
            client, conversation_id, "比较一下方案", client_message_id="w09-compare"
        )
        assert wait_for_run(client, compared["run_id"])["status"] == "COMPLETED"
        events_compare = read_all_events(client, compared["run_id"])
        assert "compare_trips" in _tool_names(events_compare)
        assert not _events_of(events_compare, "canvas.updated")

        recommended = post_message(
            client, conversation_id, "推荐经济方案", client_message_id="w09-recommend"
        )
        assert wait_for_run(client, recommended["run_id"])["status"] == "COMPLETED"
        events_recommend = read_all_events(client, recommended["run_id"])
        assert "recommend_trips" in _tool_names(events_recommend)
        recommend_context = model.calls[-1][0].content
        assert "recommend_trips" in recommend_context
        assert '"profile":"ECONOMY"' in recommend_context

        combined = post_message(
            client,
            conversation_id,
            "第一套去程和第二套返程组合",
            client_message_id="w09-combo",
        )
        assert wait_for_run(client, combined["run_id"])["status"] == "COMPLETED"
        events_combo = read_all_events(client, combined["run_id"])
        canvas_events = _events_of(events_combo, "canvas.updated")
        assert len(canvas_events) == 1
        assert canvas_events[0]["payload"]["revision"] == 2
        assert "modify_trip" in _tool_names(events_combo)
        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 2,
        }
        canvas2 = state2["focus"]["last_canvas"]
        assert canvas2["comparison"]["revision"] == 2
        assert canvas2["comparison"]["result_set_id"] == canvas2["result_set_id"]
        assert canvas2["result_set_id"] != first_set_id
        plan2 = client.get(f"/api/trips/{plan_id}").json()["plan"]
        trains2 = _leg_trains(plan2)
        assert trains2[0] == option1_trains[0]
        assert trains2[1] == option2_trains[1]
        assert len(state2["focus"]["planning_result_sets"]) == 2
        assert canvas2["result_set_id"] in state2["focus"]["planning_result_sets"]

        adopted = post_message(
            client, conversation_id, "还是选择第一套吧", client_message_id="w09-adopt"
        )
        assert wait_for_run(client, adopted["run_id"])["status"] == "COMPLETED"
        events_adopt = read_all_events(client, adopted["run_id"])
        assert len(_events_of(events_adopt, "canvas.updated")) == 1
        assert "modify_trip" in _tool_names(events_adopt)
        state3 = _state(client, conversation_id)
        assert state3["focus"]["active_plan"]["revision"] == 3
        plan3 = client.get(f"/api/trips/{plan_id}").json()["plan"]
        trains3 = _leg_trains(plan3)
        assert trains3 == option1_trains
        assert len(state3["focus"]["planning_result_sets"]) == 3
        snapshot3 = state3["focus"]["planning_result_sets"]
        assert len(snapshot3) <= 3
        assert state3["focus"]["last_canvas"]["comparison"]["adoptable"] is True

        fuzzy = post_message(
            client,
            conversation_id,
            "选最便宜的那个，但是返程不要太晚",
            client_message_id="w09-fuzzy",
        )
        assert wait_for_run(client, fuzzy["run_id"])["status"] == "COMPLETED"
        events_fuzzy = read_all_events(client, fuzzy["run_id"])
        assert not {
            "modify_trip",
            "compare_trips",
            "recommend_trips",
        } & set(_tool_names(events_fuzzy))
        assert not _events_of(events_fuzzy, "canvas.updated")
        state4 = _state(client, conversation_id)
        assert state4["focus"]["active_plan"]["revision"] == 3
        assert client.get(f"/api/trips/{plan_id}").json()["revision"] == 3

        again = post_message(
            client, conversation_id, "推荐时间优先方案", client_message_id="w09-recommend-2"
        )
        assert wait_for_run(client, again["run_id"])["status"] == "COMPLETED"
        events_again = read_all_events(client, again["run_id"])
        assert "recommend_trips" in _tool_names(events_again)
        assert '"profile":"TIME"' in model.calls[-1][0].content
        assert _state(client, conversation_id)["focus"]["active_plan"]["revision"] == 3


def test_rest_patch_selection_sync_conflicts_and_followup_conversation(
    settings: Settings,
) -> None:
    model = ControlledModel(answers=[["已规划"], ["已调整为三人"]])
    with app_with_tools(settings, model) as (_database, _registry, _app, client):
        conversation_id = create_conversation(client, "PATCH采用")
        first = post_message(
            client, conversation_id, PLAN_TEXT, client_message_id="w09-patch-plan"
        )
        assert wait_for_run(client, first["run_id"])["status"] == "COMPLETED"
        state1 = _state(client, conversation_id)
        plan_id = state1["focus"]["active_plan"]["trip_id"]
        canvas1 = state1["focus"]["last_canvas"]
        comparison = canvas1["comparison"]
        first_set_id = canvas1["result_set_id"]
        options = comparison["options"]
        chosen = options[1]
        chosen_trains = [
            [leg["train_number"] for leg in segment["legs"]]
            for segment in sorted(chosen["segments"], key=lambda item: item["position"])
        ]
        messages_before = _messages(client, conversation_id)
        branches_before = _branches(client, conversation_id)

        patched = client.patch(
            f"/api/trips/{plan_id}",
            json={
                "expected_revision": 1,
                "changes": {
                    "selection": {
                        "result_set_id": first_set_id,
                        "option_id": chosen["option_id"],
                    }
                },
            },
        )
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["revision"] == 2
        assert body["changes"]["selection"]["option_id"] == chosen["option_id"]
        assert body["affected_segments"] == [1, 2]
        assert _leg_trains(body["plan"]) == chosen_trains
        assert body["canvas"]["revision"] == 2
        assert body["canvas"]["total_price_fen"] == chosen["total_price_fen"]
        assert body["canvas"]["comparison"]["revision"] == 2
        new_set_id = body["canvas"]["result_set_id"]
        assert new_set_id != first_set_id
        assert body["canvas"]["comparison"]["result_set_id"] == new_set_id
        assert body["canvas"]["comparison"]["adoptable"] is True

        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 2,
        }
        assert state2["focus"]["last_canvas"]["revision"] == 2
        sets2 = state2["focus"]["planning_result_sets"]
        assert len(sets2) == 2
        assert first_set_id in sets2 and new_set_id in sets2
        assert _messages(client, conversation_id) == messages_before
        assert _branches(client, conversation_id) == branches_before

        stale_set = client.patch(
            f"/api/trips/{plan_id}",
            json={
                "expected_revision": 2,
                "changes": {
                    "selection": {
                        "result_set_id": first_set_id,
                        "option_id": options[0]["option_id"],
                    }
                },
            },
        )
        assert stale_set.status_code == 409, stale_set.text
        assert stale_set.json()["error"]["code"] == "PLAN_CONFLICT"
        assert "原计划已保留" in stale_set.json()["error"]["message"]
        stale_revision = client.patch(
            f"/api/trips/{plan_id}",
            json={
                "expected_revision": 1,
                "changes": {
                    "selection": {
                        "result_set_id": new_set_id,
                        "option_id": options[0]["option_id"],
                    }
                },
            },
        )
        assert stale_revision.status_code == 409, stale_revision.text
        error = stale_revision.json()["error"]
        assert error["code"] == "REVISION_CONFLICT"
        assert error["latest_revision"] == 2
        for bad in (
            {
                "expected_revision": 2,
                "changes": {
                    "selection": {
                        "result_set_id": new_set_id,
                        "option_id": options[0]["option_id"],
                        "segment_option_ids": [options[0]["option_id"]] * 2,
                    }
                },
            },
            {
                "expected_revision": 2,
                "changes": {
                    "selection": {
                        "result_set_id": new_set_id,
                        "option_id": options[0]["option_id"],
                    },
                    "title": "混入",
                },
            },
        ):
            invalid = client.patch(f"/api/trips/{plan_id}", json=bad)
            assert invalid.status_code == 422, (bad, invalid.text)
        flattened = client.patch(
            f"/api/trips/{plan_id}",
            json={
                "expected_revision": 2,
                "selection": {
                    "result_set_id": str(uuid.uuid4()),
                    "option_id": options[0]["option_id"],
                },
            },
        )
        assert flattened.status_code == 409, flattened.text
        assert flattened.json()["error"]["code"] == "PLAN_CONFLICT"

        assert client.get(f"/api/trips/{plan_id}").json()["revision"] == 2
        followup = post_message(
            client, conversation_id, "改成三个人", client_message_id="w09-patch-follow"
        )
        assert wait_for_run(client, followup["run_id"])["status"] == "COMPLETED"
        events = read_all_events(client, followup["run_id"])
        assert len(_events_of(events, "canvas.updated")) == 1
        assert "modify_trip" in _tool_names(events)
        state3 = _state(client, conversation_id)
        assert state3["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 3,
        }
        assert (
            state3["focus"]["last_canvas"]["total_price_fen"]
            == chosen["total_price_fen"] // 2 * 3
        )
        assert "planning_result_sets" in state3["focus"]
        assert len(state3["focus"]["planning_result_sets"]) == 3
        assert _messages(client, conversation_id)[: len(messages_before)] == messages_before
        detail = client.get(f"/api/trips/{plan_id}").json()
        assert detail["revision"] == 3
        assert detail["canvas"]["comparison"] is None
