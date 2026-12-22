from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from run_support import ControlledModel
from w10_ticketing_support import NOW
from w11_refund_support import inventory_snapshot, ticket_status_map
from w12_change_support import (
    build_change_env,
    order_ticket,
    pick_replacement,
)

from app.agent.tool_registry import create_tool_registry
from app.core.config import Settings
from app.main import create_app
from app.nlp.service import SemanticService
from app.ticketing.schemas import GetOrderDetailsData


def _app(env, settings: Settings):  # type: ignore[no-untyped-def]
    registry = create_tool_registry(env.database, clock=lambda: NOW, settings=settings)
    model = ControlledModel(answers=[["已处理"]])
    return create_app(
        settings,
        database=env.database,
        chat_model=model,
        semantic_service=SemanticService(local_predictor=None),
        tool_registry=registry,
    )


def test_change_candidates_and_change_estimate_rest_are_readonly_and_validated(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        app = _app(env, settings)
        with TestClient(app) as client:
            target = order_ticket(env.order, passenger_name="小王", segment_position=2)
            candidate_id, seat_type, price, _ = pick_replacement(env.database, target)
            before_detail = client.get(f"/api/orders/{env.order.order_id}").json()
            before_inventory = inventory_snapshot(env.database)
            before_statuses = ticket_status_map(env.database)

            candidates_response = client.get(
                f"/api/orders/{env.order.order_id}/change-candidates",
                params={"ticket_id": str(target)},
            )
            assert candidates_response.status_code == 200, candidates_response.text
            candidates = candidates_response.json()
            assert candidates["order_id"] == str(env.order.order_id)
            assert candidates["ticket_id"] == str(target)
            assert len(candidates["items"]) >= 2
            assert any(
                item["candidate_id"] == str(candidate_id)
                and item["seat_type"] == seat_type.value
                and item["price_fen"] == price
                for item in candidates["items"]
            )
            assert {item["source"] for item in candidates["items"]} == {"LOCAL_SIMULATED"}
            assert all(
                item["remaining"] >= 1 and item["price_fen"] >= 0
                for item in candidates["items"]
            )
            assert client.get(
                f"/api/orders/{uuid.uuid4()}/change-candidates",
                params={"ticket_id": str(target)},
            ).status_code == 404
            assert client.get(
                f"/api/orders/{env.order.order_id}/change-candidates",
                params={"ticket_id": str(uuid.uuid4())},
            ).status_code == 422
            assert client.get(
                f"/api/orders/{env.order.order_id}/change-candidates",
            ).status_code == 422

            estimate_response = client.post(
                f"/api/orders/{env.order.order_id}/change-estimate",
                json={
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
            )
            assert estimate_response.status_code == 200, estimate_response.text
            body = estimate_response.json()
            assert body["order_id"] == str(env.order.order_id)
            assert body["action"] == "CHANGE"
            assert body["fee_rule_version"] == "12306-window-endorse@2026-12-20#qa-9"
            assert body["fee_rule_source"] and "改签" in body["fee_rule_source"]
            assert len(body["items"]) == 1
            item = body["items"][0]
            assert item["ticket_id"] == str(target)
            assert item["new_candidate_id"] == str(candidate_id)
            assert item["new_price_fen"] == price
            assert item["price_difference_fen"] == price - item["price_fen"]
            assert item["settlement_fen"] == (
                item["price_difference_fen"] + item["fee_fen"]
            )
            assert body["total_fee_fen"] == item["fee_fen"]
            assert body["total_price_difference_fen"] == item["price_difference_fen"]
            assert body["total_settlement_fen"] == item["settlement_fen"]
            assert body["settlement_direction"] in {"PAY", "REFUND", "EVEN"}
            assert len(body["change_segments"]) == 1
            assert body["change_impact"]["ticket_count"] == 1
            assert body["change_impact"]["modifies_online_inventory"] is False
            assert body["change_impact"]["real_payment"] is False
            assert body["segments"] == [] and body["impact"] is None

            # 只读：订单/票据/历史/待办/库存完全不变
            assert client.get(f"/api/orders/{env.order.order_id}").json() == before_detail
            assert ticket_status_map(env.database) == before_statuses
            assert inventory_snapshot(env.database) == before_inventory

            # 参数校验与错误体
            bad_requests = [
                {
                    "ticket_ids": [],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
                {
                    "ticket_ids": [str(target)],
                    "replacements": [],
                },
                {
                    "ticket_ids": [str(target), str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
                {
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(uuid.uuid4()),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
                {
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                    "bogus": 1,
                },
                {
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": "UNKNOWN",
                        }
                    ],
                },
            ]
            for payload in bad_requests:
                assert client.post(
                    f"/api/orders/{env.order.order_id}/change-estimate",
                    json=payload,
                ).status_code == 422, payload
            assert client.post(
                f"/api/orders/{uuid.uuid4()}/change-estimate",
                json={
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(candidate_id),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
            ).status_code == 404
            unknown_candidate = client.post(
                f"/api/orders/{env.order.order_id}/change-estimate",
                json={
                    "ticket_ids": [str(target)],
                    "replacements": [
                        {
                            "ticket_id": str(target),
                            "candidate_id": str(uuid.uuid4()),
                            "seat_type": seat_type.value,
                        }
                    ],
                },
            )
            assert unknown_candidate.status_code == 200
            unknown_body = unknown_candidate.json()
            assert unknown_body["total_fee_fen"] is None
            assert unknown_body["total_settlement_fen"] is None
            assert unknown_body["items"][0]["reason_code"] == "REPLACEMENT_NOT_FOUND"
            assert client.get(f"/api/orders/{env.order.order_id}").json() == before_detail
            assert inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()


def test_order_detail_exposes_changed_and_replacement_ticket_trace_after_rest_readonly(
    settings: Settings,
) -> None:
    env = build_change_env(settings)
    try:
        # 接口在无写路径下不变；直接通过领域确认构造后详情可读两张票与事件。
        from w10_ticketing_support import create_conversation

        from app.ticketing import service as ticketing_service
        from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement

        target = order_ticket(env.order, passenger_name="小王", segment_position=2)
        candidate_id, seat_type, _, _ = pick_replacement(env.database, target)
        with env.database.session() as session:
            quote = ticketing_service.prepare_change(
                session,
                PrepareChangeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[target],
                    replacements=[
                        TicketReplacement(
                            ticket_id=target,
                            candidate_id=candidate_id,
                            seat_type=seat_type,
                        )
                    ],
                ),
                conversation_id=create_conversation(env.database),
                now=NOW,
            )
        result = ticketing_service.confirm_change(
            env.database, quote.operation_id, now=NOW
        )
        assert result.succeeded
        app = _app(env, settings)
        with TestClient(app) as client:
            detail = client.get(f"/api/orders/{env.order.order_id}").json()
            parsed = GetOrderDetailsData.model_validate(detail)
            old = next(item for item in parsed.tickets if item.ticket_id == target)
            new = next(
                item for item in parsed.tickets if item.replaces_ticket_id == target
            )
            assert old.status == "CHANGED" and new.status == "ISSUED"
            assert parsed.status == "ISSUED" and parsed.ticket_count == 4
            assert parsed.history[-1].event_type == "CHANGE_SUCCEEDED"
            assert set(parsed.history[-1].ticket_ids) == {target, new.ticket_id}
            events = client.get(f"/api/orders/{env.order.order_id}/events").json()
            assert events["items"][-1]["event_type"] == "CHANGE_SUCCEEDED"
    finally:
        env.close()


def test_order_summary_and_departure_date_filter_exclude_changed_old_ticket_dates(
    settings: Settings,
) -> None:
    from sqlalchemy import select
    from w10_ticketing_support import create_conversation
    from w12_change_support import set_candidate_price, ticket_snapshot

    from app.core.time import SHANGHAI_TZ, to_utc
    from app.railway.enums import SeatType
    from app.railway.models import SimulatedInventory, SimulatedService, Station
    from app.ticketing import service as ticketing_service
    from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement

    env = build_change_env(settings, mode="one_way", passenger_count=1)
    try:
        old_ticket = env.order.tickets[0].ticket_id
        old_snapshot = ticket_snapshot(env.database, old_ticket)
        old_date = old_snapshot.departure_at.astimezone(SHANGHAI_TZ).date()
        with env.database.session() as session:
            origin = session.scalar(
                select(Station).where(
                    Station.station_code == old_snapshot.origin_station.station_code
                )
            )
            destination = session.scalar(
                select(Station).where(
                    Station.station_code
                    == old_snapshot.destination_station.station_code
                )
            )
            assert origin is not None and destination is not None
            services = list(
                session.scalars(
                    select(SimulatedService)
                    .where(
                        SimulatedService.origin_station_id == origin.id,
                        SimulatedService.destination_station_id == destination.id,
                        SimulatedService.departure_at > to_utc(NOW),
                    )
                    .order_by(SimulatedService.departure_at.asc())
                )
            )
            chosen: tuple[uuid.UUID, SeatType, int] | None = None
            for service in services:
                new_date = to_utc(service.departure_at).astimezone(SHANGHAI_TZ).date()
                if new_date == old_date:
                    continue
                inventory = session.scalar(
                    select(SimulatedInventory).where(
                        SimulatedInventory.service_id == service.id,
                        SimulatedInventory.remaining.is_not(None),
                        SimulatedInventory.remaining > 0,
                        SimulatedInventory.price_fen.is_not(None),
                    )
                )
                if inventory is None:
                    continue
                chosen = (
                    service.id,
                    SeatType(inventory.seat_type),
                    int(inventory.price_fen),
                )
                break
        assert chosen is not None
        new_candidate_id, new_seat_type, _price = chosen
        set_candidate_price(
            env.database, new_candidate_id, new_seat_type.value, old_snapshot.price_fen
        )
        with env.database.session() as session:
            quote = ticketing_service.prepare_change(
                session,
                PrepareChangeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[old_ticket],
                    replacements=[
                        TicketReplacement(
                            ticket_id=old_ticket,
                            candidate_id=new_candidate_id,
                            seat_type=new_seat_type,
                        )
                    ],
                ),
                conversation_id=create_conversation(env.database),
                now=NOW,
            )
        result = ticketing_service.confirm_change(
            env.database, quote.operation_id, now=NOW
        )
        assert result.succeeded and result.order is not None
        new_ticket = next(
            item
            for item in result.order.tickets
            if item.replaces_ticket_id == old_ticket
        )
        new_date = new_ticket.departure_at.astimezone(SHANGHAI_TZ).date()
        assert new_date != old_date
        app = _app(env, settings)
        with TestClient(app) as client:
            items = client.get("/api/orders").json()["items"]
            assert len(items) == 1
            summary = items[0]
            assert summary["departure_date"] == new_date.isoformat()
            assert summary["end_date"] == new_date.isoformat()
            assert summary["status"] == "ISSUED"
            assert summary["ticket_count"] == 1
            assert summary["total_amount_fen"] == old_snapshot.price_fen
            old_filtered = client.get(
                "/api/orders",
                params={"departure_date": old_date.isoformat()},
            ).json()["items"]
            assert old_filtered == []
            new_filtered = client.get(
                "/api/orders",
                params={"departure_date": new_date.isoformat()},
            ).json()["items"]
            assert [item["order_id"] for item in new_filtered] == [
                str(env.order.order_id)
            ]
    finally:
        env.close()
