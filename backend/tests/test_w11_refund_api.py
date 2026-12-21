from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from run_support import (
    ControlledModel,
    create_conversation,
    post_message,
    read_all_events,
    wait_for_run,
)
from w10_ticketing_support import NOW
from w11_refund_support import (
    build_refund_env,
    inventory_snapshot,
    ticket_id,
    ticket_status_map,
)

from app.agent.tool_registry import create_tool_registry
from app.core.config import Settings
from app.main import create_app
from app.nlp.service import SemanticService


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


def test_refund_estimate_rest_endpoint_readonly_validation_and_errors(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        app = _app(env, settings)
        with TestClient(app) as client:
            target = ticket_id(env.order, passenger_name="小王", segment_position=2)
            before_detail = client.get(f"/api/orders/{env.order.order_id}").json()
            before_inventory = inventory_snapshot(env.database)
            before_statuses = ticket_status_map(env.database)
            response = client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(target)]},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["order_id"] == str(env.order.order_id)
            assert body["action"] == "REFUND"
            assert len(body["items"]) == 1
            item = body["items"][0]
            assert item["ticket_id"] == str(target)
            assert item["fee_fen"] is not None and item["refund_amount_fen"] is not None
            assert item["rule_version"] == "12306-window-refund@2026-12-20#qa-5"
            assert body["total_fee_fen"] == item["fee_fen"]
            assert body["total_refund_fen"] == item["refund_amount_fen"]
            assert body["fee_rule_version"] == "12306-window-refund@2026-12-20#qa-5"
            assert body["fee_rule_source"] and "2026-12-20" in body["fee_rule_source"]
            assert len(body["segments"]) == 1
            assert body["segments"][0]["segment_position"] == 2
            assert body["impact"]["ticket_count"] == 1
            assert body["impact"]["order_status_after"] == "PARTIALLY_REFUNDED"
            assert body["impact"]["modifies_online_inventory"] is False
            # 只读：无待办/订单/票据/事件/库存变化。
            assert ticket_status_map(env.database) == before_statuses
            assert inventory_snapshot(env.database) == before_inventory
            after_detail = client.get(f"/api/orders/{env.order.order_id}").json()
            assert after_detail == before_detail
            assert len(client.get("/api/orders").json()["items"]) == 1

            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": []},
            ).status_code == 422
            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(target), str(target)]},
            ).status_code == 422
            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(target)], "bogus": 1},
            ).status_code == 422
            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": ["bad"]},
            ).status_code == 422
            assert client.post(
                f"/api/orders/{uuid.uuid4()}/refund-estimate",
                json={"ticket_ids": [str(target)]},
            ).status_code == 404
            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(uuid.uuid4())]},
            ).status_code == 422
            assert client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(target)], "action": "REFUND"},
            ).status_code == 422
            # 无直接退票写接口，所有写请求被拒绝且不改变数据。
            for method, path in (
                ("post", f"/api/orders/{env.order.order_id}/refund"),
                ("patch", f"/api/orders/{env.order.order_id}"),
                ("delete", f"/api/orders/{env.order.order_id}"),
            ):
                write = client.request(method.upper(), path, json={})
                assert write.status_code >= 400
            assert client.get(f"/api/orders/{env.order.order_id}").json()["status"] == "ISSUED"
            assert inventory_snapshot(env.database) == before_inventory
            assert len(client.get("/api/orders").json()["items"]) == 1
    finally:
        env.close()


def test_refund_estimate_rest_unknown_rule_reports_no_definite_amount(
    settings: Settings,
) -> None:
    env = build_refund_env(
        settings, mode="one_way", passenger_count=1, with_knowledge=False
    )
    try:
        app = _app(env, settings)
        with TestClient(app) as client:
            target = ticket_id(env.order, passenger_name="本人", segment_position=1)
            before_inventory = inventory_snapshot(env.database)
            response = client.post(
                f"/api/orders/{env.order.order_id}/refund-estimate",
                json={"ticket_ids": [str(target)]},
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["items"][0]["fee_fen"] is None
            assert body["items"][0]["rule_version"] is None
            assert body["items"][0]["reason_code"] == "REFUND_RULE_UNAVAILABLE"
            assert body["total_fee_fen"] is None
            assert body["total_refund_fen"] is None
            assert body["fee_rule_version"] is None
            assert body["impact"]["local_inventory_restorations"][0]["restore_count"] == 1
            assert inventory_snapshot(env.database) == before_inventory
            # 对话中退票准备同样拒绝并保持无待办；不能绕过规则办理。
            conversation_id = create_conversation(client, "缺规则退票")
            posted = post_message(
                client,
                conversation_id,
                f"申请退票 订单号 {env.order.order_number} 车票 {target}",
                client_message_id="w11-rest-unknown-rule",
            )
            assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
            events = read_all_events(client, posted["run_id"])
            tools = [
                event["payload"].get("tool")
                for event in events
                if event["type"] == "task.started"
            ]
            assert "prepare_refund" in tools
            assert any(
                event["type"] == "task.failed"
                and event["payload"].get("tool") == "prepare_refund"
                and event["payload"].get("error", {}).get("code")
                == "REFUND_RULE_UNAVAILABLE"
                for event in events
            )
            detail = client.get(f"/api/conversations/{conversation_id}").json()
            pending = detail["state"]["focus"].get("working_memory", {}).get(
                "pending_operation"
            )
            assert pending is None
            assert client.get(f"/api/orders/{env.order.order_id}").json()["status"] == "ISSUED"
            assert inventory_snapshot(env.database) == before_inventory
    finally:
        env.close()


def test_refund_rest_conversation_path_explicit_ticket_ids_refresh_and_plan_delete(
    settings: Settings,
) -> None:
    env = build_refund_env(settings, mode="round_trip", passenger_count=2)
    try:
        app = _app(env, settings)
        with TestClient(app) as client:
            target = ticket_id(env.order, passenger_name="小王", segment_position=2)
            conversation_id = create_conversation(client, "订单页退票路径")
            prepare_text = (
                f"申请退票 订单号 {env.order.order_number} 车票 {target}"
            )
            posted = post_message(
                client,
                conversation_id,
                prepare_text,
                client_message_id="w11-rest-prepare",
            )
            assert wait_for_run(client, posted["run_id"])["status"] == "COMPLETED"
            prepare_events = read_all_events(client, posted["run_id"])
            tools = [
                event["payload"].get("tool")
                for event in prepare_events
                if event["type"] == "task.started"
            ]
            assert "prepare_refund" in tools
            assert [tool for tool in tools if tool != "deepseek_chat"] == [
                "prepare_refund"
            ]
            detail_state = client.get(f"/api/conversations/{conversation_id}").json()
            pending = detail_state["state"]["focus"]["working_memory"]["pending_operation"]
            assert pending["operation_type"] == "REFUND"
            assert pending["status"] == "PENDING"
            assert pending["targets"] == [str(target)]
            assert pending["quote"]["quote_type"] == "REFUND"
            assert pending["quote"]["order_id"] == str(env.order.order_id)
            assert pending["quote"]["fee_rule_version"]
            assert client.get(f"/api/orders/{env.order.order_id}").json()["status"] == "ISSUED"
            before_inventory = inventory_snapshot(env.database)

            confirm = post_message(
                client,
                conversation_id,
                "确认退票",
                client_message_id="w11-rest-confirm",
            )
            assert wait_for_run(client, confirm["run_id"])["status"] == "COMPLETED"
            confirm_events = read_all_events(client, confirm["run_id"])
            assert any(
                event["type"] == "task.completed"
                and event["payload"].get("tool") == "confirm_pending_operation"
                and event["payload"].get("display_text") == "确认模拟退票"
                for event in confirm_events
            )
            after_state = client.get(f"/api/conversations/{conversation_id}").json()
            done = after_state["state"]["focus"]["working_memory"]["pending_operation"]
            assert done["status"] == "SUCCEEDED" and done["confirmed"] is True
            assert any(
                ref.get("kind") == "order" and ref.get("id") == str(env.order.order_id)
                for ref in after_state["state"]["result_refs"]
            )
            detail = client.get(f"/api/orders/{env.order.order_id}").json()
            assert detail["status"] == "PARTIALLY_REFUNDED"
            assert [event["event_type"] for event in detail["history"]] == [
                "BOOKING_ISSUED",
                "REFUND_SUCCEEDED",
            ]
            refunded = next(
                item for item in detail["tickets"] if item["ticket_id"] == str(target)
            )
            assert refunded["status"] == "REFUNDED"
            assert sum(1 for item in detail["tickets"] if item["status"] == "ISSUED") == 3
            after_inventory = inventory_snapshot(env.database)
            changed = {
                key for key in before_inventory if before_inventory[key] != after_inventory[key]
            }
            assert len(changed) == 1
            assert after_inventory[next(iter(changed))] == (
                before_inventory[next(iter(changed))] or 0
            ) + 1
            # 刷新（重复 GET）后票态与退票历史一致。
            refreshed = client.get(f"/api/orders/{env.order.order_id}").json()
            assert refreshed["tickets"] == detail["tickets"]
            assert refreshed["history"] == detail["history"]
            assert refreshed["status"] == "PARTIALLY_REFUNDED"
            # 删除原计划不抹去退款事实。
            deleted = client.delete(
                f"/api/trips/{env.ticketing.plan.id}", params={"expected_revision": 1}
            )
            assert deleted.status_code == 204, deleted.text
            after_delete = client.get(f"/api/orders/{env.order.order_id}").json()
            assert after_delete["trip_id"] is None
            assert after_delete["status"] == "PARTIALLY_REFUNDED"
            assert after_delete["tickets"] == detail["tickets"]
            assert after_delete["history"] == detail["history"]
    finally:
        env.close()


__all__ = []
