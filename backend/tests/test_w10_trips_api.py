from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from run_support import (
    ControlledModel,
    create_conversation,
)
from sqlalchemy import func, select
from tools_api_support import FIXED_NOW, app_with_tools
from trips_test_support import (
    _draft,
    _leg,
    _local,
    _segment,
    _station_location,
)

from app.core.config import Settings
from app.trips import service as trips_service
from app.trips.enums import TripStatus
from app.trips.models import Passenger, Trip
from app.trips.schemas import (
    TripDraft,
    TripPlan,
)


def _simple_draft(
    passenger_ids: list[uuid.UUID],
    *,
    title: str,
    departure: date = date(2026, 12, 25),
    status: TripStatus = TripStatus.DRAFT,
    price_fen: int | None = 10000,
) -> TripDraft:
    month = departure.month
    segment = _segment(
        1,
        _station_location("HKN"),
        _station_location("AOH"),
        departure_date=departure,
        legs=[
            _leg(
                "HKN",
                "AOH",
                _local(departure.day, 8, month=month),
                _local(departure.day, 12, month=month),
                price_fen=price_fen,
            )
        ],
    )
    return _draft(*passenger_ids, title=title, status=status, segments=[segment])


def _create_simple_trip(
    database: Any,
    passenger_ids: list[uuid.UUID],
    *,
    title: str,
    departure: date = date(2026, 12, 25),
    status: TripStatus = TripStatus.DRAFT,
    price_fen: int | None = 10000,
) -> TripPlan:
    with database.session() as session:
        return trips_service.create_trip(
            session,
            _simple_draft(
                passenger_ids,
                title=title,
                departure=departure,
                status=status,
                price_fen=price_fen,
            ),
            now=FIXED_NOW,
        )


def _passenger_ids(database: Any) -> list[uuid.UUID]:
    with database.session() as session:
        return list(
            session.scalars(select(Passenger.id).order_by(Passenger.position))
        )


def _state(client: Any, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def test_rest_list_save_rename_copy_delete_flow_conflicts_and_validation(
    settings: Settings,
) -> None:
    with app_with_tools(settings, ControlledModel(answers=[])) as (
        database,
        _registry,
        _app,
        client,
    ):
        passengers = _passenger_ids(database)
        assert len(passengers) == 5
        draft = _create_simple_trip(
            database, passengers[:2], title="草稿计划", departure=date(2026, 12, 25)
        )
        ended = _create_simple_trip(
            database,
            passengers[2:4],
            title="已结束计划",
            departure=date(2026, 12, 19),
            status=TripStatus.SAVED,
        )
        listed = client.get("/api/trips")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["today"] == "2026-12-20"
        items = {item["id"]: item for item in body["items"]}
        assert set(items) == {str(draft.id), str(ended.id)}
        assert items[str(draft.id)]["cities"] == ["武汉", "上海"]
        assert items[str(draft.id)]["departure_date"] == "2026-12-25"
        assert items[str(draft.id)]["end_date"] == "2026-12-25"
        assert items[str(draft.id)]["passenger_count"] == 2
        assert items[str(draft.id)]["passenger_names"] == ["本人", "小王"]
        assert items[str(draft.id)]["segment_count"] == 1
        assert items[str(draft.id)]["total_price_fen"] == 20000
        assert items[str(draft.id)]["status"] == "DRAFT"
        assert items[str(ended.id)]["status"] == "SAVED"
        assert items[str(draft.id)]["updated_at"].startswith("2026-12-20T02:00:00")
        by_city = client.get("/api/trips", params={"q": "上海"}).json()["items"]
        assert {item["id"] for item in by_city} == {str(draft.id), str(ended.id)}
        by_title = client.get("/api/trips", params={"q": "草稿"}).json()["items"]
        assert [item["id"] for item in by_title] == [str(draft.id)]
        assert client.get("/api/trips", params={"q": "不存在"}).json()["items"] == []
        assert client.get("/api/trips", params={"q": "x" * 201}).status_code == 422

        saved = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 1, "status": "SAVED", "title": "  已保存计划  "},
        )
        assert saved.status_code == 200, saved.text
        saved_body = saved.json()
        assert saved_body["revision"] == 2
        assert saved_body["plan"]["status"] == "SAVED"
        assert saved_body["plan"]["title"] == "已保存计划"
        assert saved_body["changes"] == {"status": "SAVED", "title": "已保存计划"}
        assert saved_body["planning"] is None
        assert saved_body["affected_segments"] == []
        assert saved_body["canvas"]["revision"] == 2
        assert saved_body["canvas"]["status"] == "SAVED"
        assert saved_body["canvas"]["title"] == "已保存计划"
        assert client.get(f"/api/trips/{draft.id}").json()["plan"]["status"] == "SAVED"

        repeated = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 2, "status": "SAVED"},
        )
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["revision"] == 3
        assert repeated.json()["changes"] == {"status": "SAVED"}
        stale = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 2, "status": "SAVED"},
        )
        assert stale.status_code == 409, stale.text
        error = stale.json()["error"]
        assert error["code"] == "REVISION_CONFLICT"
        assert error["latest_trip_id"] == str(draft.id)
        assert error["latest_revision"] == 3
        assert "3" in error["message"] and error["retryable"] is True
        assert error["request_id"]

        for bad in (
            {"expected_revision": 3, "status": "DRAFT"},
            {"expected_revision": 3, "status": "SAVED", "changes": {"title": "x"}},
            {"expected_revision": 3, "status": "SAVED", "passenger_count": 2},
            {"expected_revision": 3, "status": None},
            {"expected_revision": 3, "status": "SAVED", "bogus": 1},
            {"status": "SAVED"},
        ):
            response = client.patch(f"/api/trips/{draft.id}", json=bad)
            assert response.status_code == 422, (bad, response.text)
        for title in ("", "   ", "长" * 201):
            invalid = client.patch(
                f"/api/trips/{draft.id}",
                json={"expected_revision": 3, "status": "SAVED", "title": title},
            )
            assert invalid.status_code == 422, invalid.text
            assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
        assert (
            client.patch(
                f"/api/trips/{uuid.uuid4()}",
                json={"expected_revision": 1, "status": "SAVED"},
            ).status_code
            == 404
        )

        renamed = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 3, "title": "  新名字  "},
        )
        assert renamed.status_code == 200, renamed.text
        rename_body = renamed.json()
        assert rename_body["revision"] == 4
        assert rename_body["plan"]["title"] == "新名字"
        assert rename_body["plan"]["status"] == "SAVED"
        assert rename_body["changes"] == {"title": "新名字"}
        assert rename_body["planning"] is None
        assert rename_body["canvas"]["title"] == "新名字"
        changed_form = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 4, "changes": {"title": "再改名"}},
        )
        assert changed_form.status_code == 200, changed_form.text
        assert changed_form.json()["revision"] == 5
        assert changed_form.json()["plan"]["title"] == "再改名"
        for bad_title in ("", " \t "):
            invalid_rename = client.patch(
                f"/api/trips/{draft.id}",
                json={"expected_revision": 5, "title": bad_title},
            )
            assert invalid_rename.status_code == 422, invalid_rename.text
        overlong = client.patch(
            f"/api/trips/{draft.id}",
            json={"expected_revision": 5, "title": "题" * 201},
        )
        assert overlong.status_code == 422
        assert (
            client.patch(
                f"/api/trips/{draft.id}", json={"expected_revision": 4, "title": "过期"}
            ).status_code
            == 409
        )

        copied = client.post(
            f"/api/trips/{draft.id}/copy", json={"expected_revision": 5}
        )
        assert copied.status_code == 201, copied.text
        copy_body = copied.json()
        copy_id = copy_body["plan"]["id"]
        assert copy_id != str(draft.id)
        assert copy_body["plan"]["revision"] == 1
        assert copy_body["plan"]["status"] == "DRAFT"
        assert copy_body["plan"]["title"] == "再改名 · 副本"
        assert copy_body["canvas"]["plan_id"] == copy_id
        assert client.get(f"/api/trips/{draft.id}").json()["revision"] == 5
        custom_copy = client.post(
            f"/api/trips/{draft.id}/copy",
            json={"expected_revision": 5, "title": "  独立副本  "},
        )
        assert custom_copy.status_code == 201, custom_copy.text
        assert custom_copy.json()["plan"]["title"] == "独立副本"
        stale_copy = client.post(
            f"/api/trips/{draft.id}/copy", json={"expected_revision": 4}
        )
        assert stale_copy.status_code == 409, stale_copy.text
        assert stale_copy.json()["error"]["latest_revision"] == 5
        for bad_copy in (
            {},
            {"expected_revision": 0},
            {"expected_revision": 5, "unknown": 1},
            {"expected_revision": 5, "title": "  "},
            {"expected_revision": 5, "title": "超" * 201},
        ):
            response = client.post(f"/api/trips/{draft.id}/copy", json=bad_copy)
            assert response.status_code == 422, (bad_copy, response.text)
        assert (
            client.post(
                f"/api/trips/{uuid.uuid4()}/copy", json={"expected_revision": 1}
            ).status_code
            == 404
        )

        assert client.delete(f"/api/trips/{copy_id}").status_code == 422
        assert (
            client.delete(f"/api/trips/{copy_id}", params={"expected_revision": 9}).status_code
            == 409
        )
        deleted = client.delete(
            f"/api/trips/{copy_id}", params={"expected_revision": 1}
        )
        assert deleted.status_code == 204, deleted.text
        assert client.get(f"/api/trips/{copy_id}").status_code == 404
        assert (
            client.delete(
                f"/api/trips/{copy_id}", params={"expected_revision": 1}
            ).status_code
            == 404
        )
        stale_delete = client.delete(
            f"/api/trips/{draft.id}", params={"expected_revision": 1}
        )
        assert stale_delete.status_code == 409
        assert stale_delete.json()["error"]["latest_revision"] == 5
        remaining = client.get("/api/trips").json()["items"]
        assert str(draft.id) in {item["id"] for item in remaining}
        assert len(client.get("/api/passengers").json()["items"]) == 5
        with database.session() as session:
            assert session.get(Trip, uuid.UUID(copy_id)) is None
            assert session.scalar(select(func.count()).select_from(Passenger)) == 5


def test_conversation_trip_binding_sync_on_save_rename_copy_and_delete(
    settings: Settings,
) -> None:
    with app_with_tools(settings, ControlledModel(answers=[])) as (
        database,
        _registry,
        _app,
        client,
    ):
        passengers = _passenger_ids(database)
        trip = _create_simple_trip(database, passengers[:2], title="绑定计划")
        created = client.post("/api/conversations", json={"trip_id": str(trip.id)})
        assert created.status_code == 201, created.text
        conversation_id = created.json()["id"]
        assert created.json()["title"] == "绑定计划"
        state = _state(client, conversation_id)
        assert state["focus"]["active_plan"] == {
            "trip_id": str(trip.id),
            "revision": 1,
        }
        assert state["focus"]["last_canvas"]["plan_id"] == str(trip.id)
        assert state["result_refs"] == [
            {"kind": "trip", "id": str(trip.id), "revision": 1}
        ]
        unrelated_id = create_conversation(client, "无关会话")
        unrelated_before = _state(client, unrelated_id)

        saved = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 1, "status": "SAVED"},
        )
        assert saved.status_code == 200, saved.text
        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"] == {
            "trip_id": str(trip.id),
            "revision": 2,
        }
        assert state2["focus"]["last_canvas"]["revision"] == 2
        assert state2["focus"]["last_canvas"]["status"] == "SAVED"
        assert state2["result_refs"][-1] == {
            "kind": "trip",
            "id": str(trip.id),
            "revision": 2,
        }
        assert _state(client, unrelated_id) == unrelated_before

        renamed = client.patch(
            f"/api/trips/{trip.id}",
            json={"expected_revision": 2, "title": "重命名后"},
        )
        assert renamed.status_code == 200, renamed.text
        state3 = _state(client, conversation_id)
        assert state3["focus"]["active_plan"]["revision"] == 3
        assert state3["focus"]["last_canvas"]["title"] == "重命名后"
        assert state3["result_refs"][-1]["revision"] == 3

        copied = client.post(
            f"/api/trips/{trip.id}/copy",
            json={"expected_revision": 3, "conversation_id": conversation_id},
        )
        assert copied.status_code == 201, copied.text
        copy_id = copied.json()["plan"]["id"]
        state4 = _state(client, conversation_id)
        assert state4["focus"]["active_plan"] == {
            "trip_id": copy_id,
            "revision": 1,
        }
        assert state4["focus"]["last_canvas"]["plan_id"] == copy_id
        assert state4["focus"]["last_canvas"]["revision"] == 1
        assert state4["result_refs"][-1] == {
            "kind": "trip",
            "id": copy_id,
            "revision": 1,
        }
        assert _state(client, unrelated_id) == unrelated_before

        deleted = client.delete(
            f"/api/trips/{copy_id}", params={"expected_revision": 1}
        )
        assert deleted.status_code == 204
        state5 = _state(client, conversation_id)
        assert "active_plan" not in state5["focus"]
        assert "last_canvas" not in state5["focus"]
        assert all(
            ref.get("id") != copy_id
            for ref in state5["result_refs"]
            if ref.get("kind") in {"trip", "plan"}
        )
        assert _state(client, unrelated_id) == unrelated_before

        missing = client.post(
            "/api/conversations", json={"trip_id": str(uuid.uuid4())}
        )
        assert missing.status_code == 404, missing.text
        assert client.post(
            "/api/conversations", json={"trip_id": str(trip.id), "bogus": 1}
        ).status_code == 422
        assert client.post(
            "/api/conversations", json={"trip_id": "not-a-uuid"}
        ).status_code == 422

