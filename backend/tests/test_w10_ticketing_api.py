from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from run_support import ControlledModel
from sqlalchemy import func, select, text
from w10_ticketing_support import (
    NOW,
    build_ticketing_env,
    make_quote,
    table_counts,
)

from app.agent.tool_registry import create_tool_registry
from app.core.config import Settings
from app.database.session import Database
from app.main import create_app
from app.nlp.service import SemanticService
from app.ticketing.models import Order, OrderEvent, PendingOperationRecord, Ticket
from app.ticketing.service import confirm_booking
from app.trips.models import Passenger


def _inventory(database: Database) -> list[tuple[str, str, int | None]]:
    with database.session() as session:
        return [
            (str(row[0]), str(row[1]), row[2])
            for row in session.execute(
                text(
                    "SELECT service_id, seat_type, remaining FROM simulated_inventory "
                    "ORDER BY service_id, seat_type"
                )
            ).all()
        ]


def _client(env, settings: Settings, clock=lambda: NOW):  # type: ignore[no-untyped-def]
    registry = create_tool_registry(env.database, clock=clock, settings=settings)
    model = ControlledModel(answers=[["订单查询完成"]])
    app = create_app(
        settings,
        database=env.database,
        chat_model=model,
        semantic_service=SemanticService(local_predictor=None),
        tool_registry=registry,
    )
    return app


def test_orders_rest_readonly_filters_detail_events_and_no_write_endpoints(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=2)
    try:
        app = _client(env, settings)
        with TestClient(app) as client:
            quote, conversation_id = make_quote(env)
            confirmed = confirm_booking(env.database, quote.operation_id, now=NOW)
            assert confirmed.succeeded and confirmed.order is not None
            order = confirmed.order
            before_inventory = _inventory(env.database)

            listed = client.get("/api/orders")
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert len(body["items"]) == 1
            item = body["items"][0]
            assert item["order_id"] == str(order.order_id)
            assert item["order_number"] == order.order_number
            assert item["status"] == "ISSUED"
            assert item["title"] == "武汉 ⇄ 上海"
            assert item["route_cities"] == ["武汉", "上海", "武汉"]
            assert item["departure_date"] == "2026-12-25"
            assert item["end_date"] == "2026-12-26"
            assert item["passenger_names"] == ["本人", "小王"]
            assert item["ticket_count"] == 4
            assert item["total_amount_fen"] == order.total_amount_fen

            by_number = client.get("/api/orders", params={"q": order.order_number})
            assert len(by_number.json()["items"]) == 1
            assert len(client.get("/api/orders", params={"q": "上海"}).json()["items"]) == 1
            assert len(client.get("/api/orders", params={"q": "小王"}).json()["items"]) == 1
            assert len(client.get("/api/orders", params={"q": order.title}).json()["items"]) == 1
            assert client.get("/api/orders", params={"q": "不存在"}).json()["items"] == []
            assert len(client.get("/api/orders", params={"status": "ISSUED"}).json()["items"]) == 1
            assert client.get("/api/orders", params={"status": "REFUNDED"}).json()["items"] == []
            assert len(
                client.get("/api/orders", params={"departure_date": "2026-12-25"}).json()["items"]
            ) == 1
            assert (
                client.get("/api/orders", params={"departure_date": "2026-12-27"}).json()["items"]
                == []
            )
            assert len(
                client.get("/api/orders", params={"trip_id": str(env.plan.id)}).json()["items"]
            ) == 1

            assert client.get("/api/orders", params={"status": "BOGUS"}).status_code == 422
            assert client.get("/api/orders", params={"departure_date": "12-25"}).status_code == 422
            assert client.get("/api/orders", params={"trip_id": "bad"}).status_code == 422
            assert client.get("/api/orders", params={"q": "长" * 201}).status_code == 422

            detail = client.get(f"/api/orders/{order.order_id}")
            assert detail.status_code == 200, detail.text
            detail_body = detail.json()
            assert detail_body["order_id"] == str(order.order_id)
            assert len(detail_body["tickets"]) == 4
            assert len(detail_body["history"]) == 1
            first_ticket = detail_body["tickets"][0]
            assert set(first_ticket) >= {
                "ticket_id", "order_id", "passenger_id", "passenger_name", "status",
                "price_fen", "issued_at", "trip_id", "trip_title", "segment_position",
                "leg_position", "train_number", "origin_station", "destination_station",
                "departure_at", "arrival_at", "seat_type", "source",
            }
            events = client.get(f"/api/orders/{order.order_id}/events")
            assert events.status_code == 200, events.text
            assert len(events.json()["items"]) == 1
            event = events.json()["items"][0]
            assert event["operation_id"] == str(quote.operation_id)
            assert event["event_type"] == "BOOKING_ISSUED"
            assert len(event["ticket_ids"]) == 4
            assert event["amount_fen"] == order.total_amount_fen

            assert client.get("/api/orders/not-a-uuid").status_code == 422
            assert client.get(f"/api/orders/{uuid.uuid4()}").status_code == 404
            assert client.get(f"/api/orders/{uuid.uuid4()}/events").status_code == 404

            counts_before = table_counts(env.database)
            for method, path in (
                ("post", "/api/orders"),
                ("patch", f"/api/orders/{order.order_id}"),
                ("delete", f"/api/orders/{order.order_id}"),
                ("post", f"/api/orders/{order.order_id}/events"),
                ("post", f"/api/orders/{order.order_id}/refund"),
                ("post", "/api/orders/checkout"),
            ):
                response = client.request(
                    method.upper(), path, json=None if method == "delete" else {}
                )
                assert response.status_code >= 400, (method, path, response.status_code)
                assert response.status_code != 201
            assert table_counts(env.database) == counts_before
            assert _inventory(env.database) == before_inventory

            # 修改乘车人昵称不改变已出票快照。
            passenger_id = env.passengers[0].id
            renamed = client.patch(
                f"/api/passengers/{passenger_id}", json={"display_name": "新昵称"}
            )
            assert renamed.status_code == 200, renamed.text
            after_rename = client.get(f"/api/orders/{order.order_id}").json()
            assert [t["passenger_name"] for t in after_rename["tickets"]].count("新昵称") == 0
            assert set(t["passenger_name"] for t in after_rename["tickets"]) == {"本人", "小王"}

            # 会话删除清理未提交待办；稍后验证已办理记录保留。
            quote2, conv2 = make_quote(env)
            assert client.delete(f"/api/conversations/{conv2}").status_code == 204
            with env.database.session() as session:
                pending = session.get(PendingOperationRecord, quote2.operation_id)
                assert pending is None

            # 复制计划不复制订单；删除计划保留订单/票/事件并置空 trip_id。
            copied = client.post(
                f"/api/trips/{env.plan.id}/copy",
                json={"expected_revision": 1, "title": "副本"},
            )
            assert copied.status_code == 201, copied.text
            assert len(client.get("/api/orders").json()["items"]) == 1
            deleted = client.delete(
                f"/api/trips/{env.plan.id}", params={"expected_revision": 1}
            )
            assert deleted.status_code == 204, deleted.text
            after_delete = client.get(f"/api/orders/{order.order_id}")
            assert after_delete.status_code == 200
            assert after_delete.json()["trip_id"] is None
            assert after_delete.json()["tickets"] == detail_body["tickets"]
            assert (
                client.get("/api/orders", params={"trip_id": str(env.plan.id)}).json()["items"]
                == []
            )
            assert len(client.get("/api/orders").json()["items"]) == 1

            # 会话删除保留已办理订单/票/事件，仅解除成功待办关联。
            assert client.delete(f"/api/conversations/{conversation_id}").status_code == 204
            with env.database.session() as session:
                pending_done = session.get(PendingOperationRecord, quote.operation_id)
                assert pending_done is not None
                assert pending_done.status == "SUCCEEDED"
                assert pending_done.conversation_id is None
                assert pending_done.order_id == order.order_id
                assert session.scalar(select(func.count()).select_from(Order)) == 1
                assert session.scalar(select(func.count()).select_from(Ticket)) == 4
                assert session.scalar(select(func.count()).select_from(OrderEvent)) == 1
                assert session.scalar(select(func.count()).select_from(Passenger)) >= 5
            assert client.get(f"/api/orders/{order.order_id}").status_code == 200
            assert len(client.get(f"/api/orders/{order.order_id}/events").json()["items"]) == 1
    finally:
        env.close()


def test_orders_rest_status_filter_computed_from_tickets(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=2)
    try:
        app = _client(env, settings)
        with TestClient(app) as client:
            quote1, _ = make_quote(env)
            result1 = confirm_booking(env.database, quote1.operation_id, now=NOW)
            assert result1.succeeded and result1.order is not None
            order1 = result1.order
            quote2, _ = make_quote(env)
            result2 = confirm_booking(env.database, quote2.operation_id, now=NOW)
            assert result2.succeeded and result2.order is not None
            order2 = result2.order

            with env.database.session() as session:
                ticket_ids = list(
                    session.scalars(
                        select(Ticket.id).where(Ticket.order_id == order2.order_id)
                    )
                )
                assert len(ticket_ids) == 2
                for ticket_id in ticket_ids:
                    ticket = session.get(Ticket, ticket_id)
                    assert ticket is not None
                    ticket.status = "REFUNDED"
            partial_ids = client.get(f"/api/orders/{order1.order_id}").json()["tickets"]
            with env.database.session() as session:
                first = session.get(Ticket, uuid.UUID(partial_ids[0]["ticket_id"]))
                assert first is not None
                first.status = "REFUNDED"
            assert [item["order_id"] for item in client.get(
                "/api/orders", params={"status": "REFUNDED"}
            ).json()["items"]] == [str(order2.order_id)]
            assert [item["order_id"] for item in client.get(
                "/api/orders", params={"status": "PARTIALLY_REFUNDED"}
            ).json()["items"]] == [str(order1.order_id)]
            assert client.get("/api/orders", params={"status": "ISSUED"}).json()["items"] == []
            with env.database.session() as session:
                second = session.get(Ticket, uuid.UUID(partial_ids[1]["ticket_id"]))
                assert second is not None
                second.status = "COMPLETED"
            assert [item["order_id"] for item in client.get(
                "/api/orders", params={"status": "PARTIALLY_REFUNDED"}
            ).json()["items"]] == [str(order1.order_id)]
            detail = client.get(f"/api/orders/{order1.order_id}").json()
            assert detail["status"] == "PARTIALLY_REFUNDED"
            assert len(detail["tickets"]) == 2
    finally:
        env.close()


def test_prepare_booking_service_after_plan_delete_invalidates_on_confirm(
    settings: Settings,
) -> None:
    env = build_ticketing_env(settings, mode="one_way", passenger_count=1)
    try:
        quote, _ = make_quote(env)
        with env.database.session() as session:
            from app.trips import service as trips_service

            trips_service.delete_trip(session, env.plan.id, expected_revision=1)
        result = confirm_booking(env.database, quote.operation_id, now=NOW)
        assert result.status == "INVALIDATED" and result.succeeded is False
        assert result.reason_code == "PLAN_CHANGED"
        assert table_counts(env.database)["orders"] == 0
    finally:
        env.close()
