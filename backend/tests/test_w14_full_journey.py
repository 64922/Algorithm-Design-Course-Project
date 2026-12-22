from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

from fastapi.testclient import TestClient
from rag_retrieval_support import HashingEncoder
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from sqlalchemy import text
from test_business_semantics import FakeLocalPredictor
from test_knowledge_qa_api import QueryAwareReranker

from app.agent.tool_registry import create_tool_registry
from app.conversation.state_models import parse_working_memory
from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.rag.build_index import build_knowledge_index
from app.rag.importer import DEFAULT_SOURCE_DIR, import_knowledge
from app.rag.tools import KnowledgeToolService
from app.railway.seed import seed_simulated_railway
from app.trips.seed import seed_passengers

PLAN_TEXT = (
    "帮我规划两个人从武汉到上海往返，2026-12-25出发，2026-12-26返程，总预算1500元"
)


def _api_trains(plan: dict[str, Any]) -> list[list[str]]:
    segments = sorted(plan["segments"], key=lambda item: item["position"])
    return [
        [
            leg["service_snapshot"]["train_number"]
            for leg in sorted(segment["legs"], key=lambda item: item["position"])
        ]
        for segment in segments
    ]


@contextmanager
def _journey_app(
    settings: Settings, model: ControlledModel
) -> Iterator[tuple[Database, TestClient, list[datetime]]]:
    now = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_passengers(session)
        seed_simulated_railway(
            session, start_date=date(2026, 12, 24), end_date=date(2026, 12, 27)
        )
    summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
    assert summary.ok, summary
    encoder = HashingEncoder()
    build_knowledge_index(database, settings.knowledge_index_dir, encoder)
    knowledge = KnowledgeToolService(
        database,
        index_dir=settings.knowledge_index_dir,
        encoder=encoder,
        reranker=QueryAwareReranker(),
        clock=lambda: now,
    )
    registry = create_tool_registry(
        database,
        clock=lambda: now,
        settings=settings,
        knowledge_service=knowledge,
    )
    app = create_app(
        settings,
        database=database,
        chat_model=model,
        semantic_service=SemanticService(local_predictor=FakeLocalPredictor()),
        tool_registry=registry,
    )
    with TestClient(app) as client:
        yield database, client, [now]


def _send(client: TestClient, conversation_id: str, text_value: str, key: str) -> dict[str, Any]:
    posted = post_message(client, conversation_id, text_value, client_message_id=key)
    run = wait_for_run(client, posted["run_id"], timeout=15.0)
    assert run["status"] == "COMPLETED", run
    return posted


def _state(client: TestClient, conversation_id: str) -> dict[str, Any]:
    response = client.get(f"/api/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return dict(response.json()["state"])


def _tools(events: list[dict[str, Any]]) -> list[str]:
    return [
        str(event["payload"].get("tool"))
        for event in events
        if event["type"].startswith("task.")
        and isinstance(event.get("payload"), dict)
    ]


def _inventory(database: Database) -> dict[tuple[str, str], int | None]:
    with database.session() as session:
        return {
            (str(row[0]).replace("-", "").lower(), str(row[1])): row[2]
            for row in session.execute(
                text("SELECT service_id, seat_type, remaining FROM simulated_inventory")
            ).all()
        }


def test_full_formal_journey_plan_combo_policy_resume_book_refund(
    settings: Settings,
) -> None:
    model = ControlledModel(
        answers=[
            ["已规划两人武汉往返"],
            ["已组合第一套去程与第二套返程"],
            ["符合条件的学生每学年可购买四次单程学生优惠票 [E1]"],
            ["毕业生凭盖有院校公章的学校书面证明当年可购买1次从学校所在地出发的学生优惠票 [E1]"],
            ["已把返程推迟一小时"],
            ["已生成模拟购票报价，请核对后确认"],
            ["已确认模拟购票"],
            ["已生成模拟退票报价，请核对后确认"],
            ["已确认模拟退票"],
        ]
    )
    with _journey_app(settings, model) as (database, client, _clock):
        conversation_id = create_conversation(client, "W14 完整旅程")
        _send(client, conversation_id, PLAN_TEXT, "w14-plan")
        state1 = _state(client, conversation_id)
        plan_id = state1["focus"]["active_plan"]["trip_id"]
        assert state1["focus"]["active_plan"]["revision"] == 1
        canvas1 = state1["focus"]["last_canvas"]
        assert canvas1["total_price_fen"] <= 150000
        assert len(canvas1["comparison"]["options"]) == 3
        options = canvas1["comparison"]["options"]
        first_set_id = canvas1["result_set_id"]

        _send(client, conversation_id, "第一套去程和第二套返程组合", "w14-combo")
        state2 = _state(client, conversation_id)
        assert state2["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 2,
        }
        canvas2 = state2["focus"]["last_canvas"]
        assert canvas2["result_set_id"] != first_set_id
        assert canvas2["comparison"]["result_set_id"] == canvas2["result_set_id"]
        combo_total = 0
        for position, option in ((0, options[0]), (1, options[1])):
            segment = next(
                item
                for item in option["segments"]
                if item["position"] == position + 1
            )
            combo_total += sum(leg["price_fen"] for leg in segment["legs"]) * 2
        assert canvas2["total_price_fen"] == combo_total
        combined_plan = client.get(f"/api/trips/{plan_id}").json()["plan"]
        assert _api_trains(combined_plan) == [
            [options[0]["segments"][0]["legs"][0]["train_number"]],
            [options[1]["segments"][1]["legs"][0]["train_number"]],
        ]
        saved_canvas = canvas2

        ask = _send(client, conversation_id, "学生优惠票怎么买？", "w14-policy")
        ask_events = read_all_events(client, ask["run_id"])
        assert "search_railway_knowledge" in _tools(ask_events)
        items = client.get(f"/api/conversations/{conversation_id}/messages").json()["items"]
        citation = items[-1]["citations"][0]
        assert citation["evidence_id"] == "E1"
        assert citation["version"] == "2026-12-20"
        reader = client.get(citation["reader_url"])
        assert reader.status_code == 200, reader.text
        after_ask = _state(client, conversation_id)
        assert after_ask["focus"]["active_plan"]["revision"] == 2
        assert after_ask["focus"]["last_canvas"] == saved_canvas

        _send(client, conversation_id, "那毕业生呢？", "w14-followup")
        follow_state = _state(client, conversation_id)
        resolution = follow_state["focus"]["last_knowledge_qa"]["resolution"]
        assert resolution["topic"] == "STUDENT_TICKET"
        assert resolution["is_followup"] is True
        assert resolution["followed_from"] == "学生优惠票怎么买？"
        follow_items = client.get(
            f"/api/conversations/{conversation_id}/messages"
        ).json()["items"]
        assert "毕业生" in follow_items[-1]["content"]
        assert follow_items[-1]["citations"]
        assert _state(client, conversation_id)["focus"]["last_canvas"] == saved_canvas

        saved = client.patch(
            f"/api/trips/{plan_id}",
            json={"expected_revision": 2, "status": "SAVED"},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 3
        assert saved.json()["plan"]["status"] == "SAVED"

        resumed = client.post("/api/conversations", json={"trip_id": plan_id})
        assert resumed.status_code == 201, resumed.text
        resumed_id = resumed.json()["id"]
        assert resumed_id != conversation_id
        resumed_state = _state(client, resumed_id)
        assert resumed_state["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 3,
        }
        assert resumed_state["focus"]["last_canvas"]["status"] == "SAVED"

        shift_run = _send(client, resumed_id, "把返程改到2026-12-27", "w14-return")
        shift_events = read_all_events(client, shift_run["run_id"])
        assert "modify_trip" in _tools(shift_events)
        state3 = _state(client, resumed_id)
        assert state3["focus"]["active_plan"] == {
            "trip_id": plan_id,
            "revision": 4,
        }
        canvas3 = state3["focus"]["last_canvas"]
        old_outbound = saved_canvas["segments"][0]["legs"][0]
        new_outbound = canvas3["segments"][0]["legs"][0]
        old_return = saved_canvas["segments"][1]["legs"][0]
        new_return = canvas3["segments"][1]["legs"][0]
        assert new_outbound["candidate_id"] == old_outbound["candidate_id"]
        assert new_return["candidate_id"] != old_return["candidate_id"]
        modified_plan = client.get(f"/api/trips/{plan_id}").json()["plan"]
        assert [
            segment["constraints"]["departure_date"]
            for segment in sorted(modified_plan["segments"], key=lambda item: item["position"])
        ] == ["2026-12-25", "2026-12-27"]

        inventory_before = _inventory(database)
        prepare_post = _send(
            client, resumed_id, "按这个方案买往返车票", "w14-prepare-book"
        )
        assert "prepare_booking" in _tools(
            read_all_events(client, prepare_post["run_id"])
        )
        pending_state = _state(client, resumed_id)
        pending = parse_working_memory(pending_state["focus"]).pending_operation
        assert pending is not None and pending.status == "PENDING"
        assert pending.quote["ticket_count"] == 4
        assert client.get("/api/orders").json()["items"] == []
        assert _inventory(database) == inventory_before

        confirmed = _send(client, resumed_id, "确认模拟购票", "w14-confirm-book")
        assert "confirm_pending_operation" in _tools(
            read_all_events(client, confirmed["run_id"])
        )
        orders = client.get("/api/orders").json()["items"]
        assert len(orders) == 1
        order_id = orders[0]["order_id"]
        order_number = orders[0]["order_number"]
        detail = client.get(f"/api/orders/{order_id}").json()
        assert detail["status"] == "ISSUED"
        assert len(detail["tickets"]) == 4
        assert len(detail["history"]) == 1
        assert detail["history"][0]["event_type"] == "BOOKING_ISSUED"
        assert all(item["status"] == "ISSUED" for item in detail["tickets"])
        inventory_after_buy = _inventory(database)
        assert inventory_after_buy != inventory_before
        leg_keys = {
            (item["candidate_id"].replace("-", "").lower(), item["seat_type"])
            for item in detail["tickets"]
        }
        for key in leg_keys:
            assert inventory_after_buy[key] == (inventory_before[key] or 0) - 2

        _send(client, resumed_id, "确认模拟购票", "w14-confirm-book-again")
        assert len(client.get("/api/orders").json()["items"]) == 1
        assert _inventory(database) == inventory_after_buy

        target = next(
            item
            for item in detail["tickets"]
            if item["passenger_name"] == "小王" and item["segment_position"] == 2
        )
        other_before = {
            item["ticket_id"]: item
            for item in detail["tickets"]
            if item["ticket_id"] != target["ticket_id"]
        }
        refund_ask = _send(client, resumed_id, "退小王的返程票", "w14-refund-prepare")
        assert "prepare_refund" in _tools(read_all_events(client, refund_ask["run_id"]))
        refund_pending = parse_working_memory(
            _state(client, resumed_id)["focus"]
        ).pending_operation
        assert refund_pending is not None
        assert refund_pending.operation_type == "REFUND"
        assert refund_pending.status == "PENDING"
        assert refund_pending.targets == [target["ticket_id"]]

        refunded = _send(client, resumed_id, "确认退票", "w14-refund-confirm")
        assert "confirm_pending_operation" in _tools(
            read_all_events(client, refunded["run_id"])
        )
        after_refund = client.get(f"/api/orders/{order_id}").json()
        assert after_refund["status"] == "PARTIALLY_REFUNDED"
        assert len(after_refund["history"]) == 2
        assert after_refund["history"][1]["event_type"] == "REFUND_SUCCEEDED"
        assert after_refund["history"][1]["ticket_ids"] == [target["ticket_id"]]
        statuses = {
            item["ticket_id"]: item["status"] for item in after_refund["tickets"]
        }
        assert statuses[target["ticket_id"]] == "REFUNDED"
        for ticket_id, before in other_before.items():
            assert statuses[ticket_id] == "ISSUED"
            after = next(
                item
                for item in after_refund["tickets"]
                if item["ticket_id"] == ticket_id
            )
            assert after == before
        inventory_after_refund = _inventory(database)
        target_key = (
            target["candidate_id"].replace("-", "").lower(),
            target["seat_type"],
        )
        assert (
            inventory_after_refund[target_key]
            == (inventory_after_buy[target_key] or 0) + 1
        )
        for key, value in inventory_after_buy.items():
            if key != target_key:
                assert inventory_after_refund[key] == value
        assert order_number.startswith("RM-")
        assert client.get("/api/trips").json()["items"][0]["status"] == "DRAFT"

        _send(client, resumed_id, "确认退票", "w14-refund-confirm-again")
        assert _inventory(database) == inventory_after_refund
        assert len(client.get(f"/api/orders/{order_id}/events").json()["items"]) == 2
