from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from test_w10_ticketing_api import _client
from w10_ticketing_support import NOW, build_ticketing_env, create_conversation, make_quote
from w12_change_support import build_change_env, pick_replacement

from app.agent.tool_registry import AgentContext
from app.core.config import Settings
from app.core.time import to_utc
from app.railway.models import SimulatedService
from app.ticketing.change_schemas import PrepareChangeInput, TicketReplacement
from app.ticketing.models import Ticket
from app.ticketing.service import confirm_booking, confirm_change, prepare_change


def test_order_reads_switch_at_zoned_arrival(settings: Settings) -> None:
    env = build_ticketing_env(settings, mode="round_trip", passenger_count=1)
    current = NOW
    try:
        app = _client(env, settings, clock=lambda: current)
        with TestClient(app) as client:
            quote, conversation_id = make_quote(env)
            result = confirm_booking(env.database, quote.operation_id, now=NOW)
            assert result.order is not None
            order_id = str(result.order.order_id)
            url = f"/api/orders/{order_id}"
            # 将返程设置为当地午夜前出发、次日抵达，避免只验证自然日变化。
            with env.database.session() as session:
                returning_row = session.get(Ticket, result.order.tickets[1].ticket_id)
                assert returning_row is not None
                returning_row.snapshot = {
                    **returning_row.snapshot,
                    "departure_at": "2026-12-26T23:55:00+08:00",
                    "arrival_at": "2026-12-27T00:15:00+08:00",
                    "duration_minutes": 20,
                }
            booked = client.get(url).json()
            outbound, returning = booked["tickets"]
            return_arrival = datetime.fromisoformat(returning["arrival_at"]).astimezone(UTC)
            current = return_arrival - timedelta(microseconds=1)
            in_progress = client.get(url).json()
            assert in_progress["status"] == "ISSUED"
            assert [t["status"] for t in in_progress["tickets"]] == ["COMPLETED", "ISSUED"]
            assert client.get("/api/orders", params={"status": "COMPLETED"}).json() == {"items": []}

            current = return_arrival
            arrived = client.get(url).json()
            assert arrived == {
                **booked,
                "status": "COMPLETED",
                "tickets": [{**ticket, "status": "COMPLETED"} for ticket in (outbound, returning)],
            }
            filtered = client.get("/api/orders", params={"status": "COMPLETED"}).json()
            assert [item["order_id"] for item in filtered["items"]] == [order_id]
            assert client.get("/api/orders", params={"status": "ISSUED"}).json() == {"items": []}
            assert client.get(f"{url}/events").json()["items"] == booked["history"]

            context = AgentContext(run_id=uuid.uuid4(), conversation_id=conversation_id)
            registry = app.state.tool_registry
            list_handler = registry.spec("list_orders").handler
            detail_handler = registry.spec("get_order_details").handler
            listing = list_handler({"status": "COMPLETED"}, context).model_dump(mode="json")
            assert listing["data"] == filtered
            details = detail_handler({"order_id": order_id}, context).model_dump(mode="json")
            assert details["data"] == arrived

            # 同一订单按评估时点读取，前一次查询无法写入终态。
            current = NOW
            assert client.get(url).json() == booked

            current = return_arrival
            assert client.delete(f"/api/conversations/{conversation_id}").status_code == 204
            assert client.get(url).json() == arrived
    finally:
        env.close()



def test_arrived_ticket_has_no_change_candidates_or_fee(settings: Settings) -> None:
    env = build_change_env(settings, mode="one_way", passenger_count=1)
    current = NOW
    try:
        with TestClient(_client(env.ticketing, settings, clock=lambda: current)) as client:
            ticket = env.order.tickets[0]
            url = f"/api/orders/{env.order.order_id}"
            params = {"ticket_id": str(ticket.ticket_id)}
            items = client.get(f"{url}/change-candidates", params=params).json()["items"]
            replacement = next(
                item for item in items
                if datetime.fromisoformat(item["departure_at"]) > ticket.arrival_at
            )
            current = ticket.arrival_at
            assert client.get(f"{url}/change-candidates", params=params).json()["items"] == []
            estimate = client.post(f"{url}/change-estimate", json={
                "ticket_ids": [str(ticket.ticket_id)],
                "replacements": [{
                    "ticket_id": str(ticket.ticket_id),
                    "candidate_id": replacement["candidate_id"],
                    "seat_type": replacement["seat_type"],
                }],
            })
            assert estimate.status_code == 200, estimate.text
            assert estimate.json()["items"][0]["reason_code"] == "TICKET_NOT_CHANGEABLE"
            assert estimate.json()["items"][0]["fee_fen"] is None
    finally:
        env.close()



@pytest.mark.parametrize("arrives_during_confirmation", [False, True])
def test_valid_change_quote_cannot_confirm_after_ticket_arrives(
    settings: Settings, arrives_during_confirmation: bool,
) -> None:
    env = build_change_env(settings, mode="one_way", passenger_count=1)
    try:
        ticket = env.order.tickets[0]
        candidate_id, seat, _, _ = pick_replacement(env.database, ticket.ticket_id)
        with env.database.session() as session:
            train = session.get(SimulatedService, candidate_id)
            row = session.get(Ticket, ticket.ticket_id)
            assert train is not None and row is not None
            arrival = to_utc(train.departure_at) - timedelta(minutes=3)
            departure = arrival - timedelta(minutes=15)
            row.snapshot = {
                **row.snapshot,
                "departure_at": departure.isoformat(),
                "arrival_at": arrival.isoformat(),
                "duration_minutes": 15,
            }
        # 未到达时保留既有的开车后改签规则，确认时仍在原报价有效期。
        conversation = create_conversation(env.database)
        with env.database.session() as session:
            quote = prepare_change(
                session,
                PrepareChangeInput(
                    order_id=env.order.order_id,
                    ticket_ids=[ticket.ticket_id],
                    replacements=[TicketReplacement(
                        ticket_id=ticket.ticket_id, candidate_id=candidate_id, seat_type=seat,
                    )],
                ),
                conversation_id=conversation,
                now=arrival - timedelta(minutes=1),
            )
        if arrives_during_confirmation:
            completed = confirm_change(
                env.database, quote.operation_id,
                now=arrival - timedelta(microseconds=1), clock=lambda: arrival,
            )
        else:
            completed = confirm_change(env.database, quote.operation_id, now=arrival)
        assert completed.status == "INVALIDATED"
        assert completed.reason_code == "TICKET_STATE_CHANGED"

        with TestClient(_client(env.ticketing, settings, clock=lambda: arrival)) as client:
            body = client.get(f"/api/orders/{env.order.order_id}").json()
            assert body["status"] == "COMPLETED"
            assert [item["status"] for item in body["tickets"]] == ["COMPLETED"]
            assert [event["event_type"] for event in body["history"]] == ["BOOKING_ISSUED"]
    finally:
        env.close()


@pytest.mark.parametrize("after_arrival", [False, True])
def test_ticket_issued_after_departure_does_not_complete(
    settings: Settings, after_arrival: bool,
) -> None:
    env = build_change_env(settings, mode="one_way", passenger_count=1)
    try:
        timely = env.order.tickets[0]
        if after_arrival:
            issued_at = timely.arrival_at + timedelta(seconds=1)
            quoted_at = issued_at
        else:
            issued_at = timely.departure_at + timedelta(seconds=1)
            quoted_at = timely.departure_at - timedelta(seconds=1)
        env.ticketing.result_set = env.ticketing.result_set.model_copy(update={
            "expires_at": quoted_at + timedelta(minutes=1),
        })
        quote, _ = make_quote(env.ticketing, now=quoted_at)
        late = confirm_booking(env.database, quote.operation_id, now=issued_at)
        assert late.order is not None
        checked_at = timely.arrival_at + timedelta(minutes=1)
        with TestClient(_client(env.ticketing, settings, clock=lambda: checked_at)) as client:
            url = f"/api/orders/{late.order.order_id}"
            details = client.get(url).json()
            assert details["status"] == "ISSUED"
            assert [ticket["status"] for ticket in details["tickets"]] == ["ISSUED"]
            assert details["history"] == client.get(f"{url}/events").json()["items"]
            assert [event["event_type"] for event in details["history"]] == ["BOOKING_ISSUED"]
            completed = client.get("/api/orders", params={"status": "COMPLETED"}).json()
            assert [order["order_id"] for order in completed["items"]] == [str(env.order.order_id)]
            candidates = client.get(
                f"{url}/change-candidates",
                params={"ticket_id": details["tickets"][0]["ticket_id"]},
            )
            assert candidates.status_code == 200
            assert candidates.json()["items"] == []
    finally:
        env.close()
