from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright
from streaming_mock import _mock_openai, _running_service

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests", ROOT / "frontend" / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.core.time import SHANGHAI_TZ  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.railway.seed import seed_simulated_railway  # noqa: E402

TODAY = datetime.now(SHANGHAI_TZ).date()
DEPART = TODAY + timedelta(days=3)
RETURN = TODAY + timedelta(days=4)
PLAN_TEXT = (
    f"帮我规划两个人从武汉到上海往返，{DEPART.isoformat()}出发，"
    f"{RETURN.isoformat()}返程，总预算2000元"
)
PLAN_ONE = f"帮我规划一个人从武汉到上海，{DEPART.isoformat()}出发，总预算1000元"
SEAT_LABELS = {
    "BUSINESS_CLASS": "商务座", "FIRST_CLASS": "一等座", "SECOND_CLASS": "二等座",
    "SOFT_SLEEPER": "软卧", "HARD_SLEEPER": "硬卧", "HARD_SEAT": "硬座", "NO_SEAT": "无座",
}


def _seed(database_url: str) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=TODAY - timedelta(days=5),
                end_date=TODAY + timedelta(days=8),
            )
    finally:
        database.dispose()


def yuan(fen: int | None) -> str:
    if fen is None:
        return "待核实"
    return f"¥{fen // 100}" if fen % 100 == 0 else f"¥{fen / 100:.2f}"


def wait_run(api: httpx.Client, run_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        response = api.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"等待执行超时：{last}")


def sse_events(api: httpx.Client, run_id: str) -> list[dict]:
    response = api.get(f"/api/runs/{run_id}/events")
    assert response.status_code == 200, response.text
    events: list[dict] = []
    for line in response.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def read_inventory(db_path: Path, keys: list[tuple[str, str]]) -> dict[tuple[str, str], int | None]:
    connection = sqlite3.connect(db_path)
    try:
        result: dict[tuple[str, str], int | None] = {}
        for service_id, seat_type in keys:
            row = connection.execute(
                "SELECT remaining FROM simulated_inventory WHERE service_id = ? AND seat_type = ?",
                (service_id.replace("-", "").lower(), seat_type),
            ).fetchone()
            result[(service_id, seat_type)] = row[0] if row else None
        return result
    finally:
        connection.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w10-orders-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, _model_state):
            with _running_service(tmp_path, mock_base_url, seed=_seed) as (base, db_path, _log):
                with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
                        )
                        page.set_default_timeout(15000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc)))
                        loc = page.locator
                        label = page.get_by_label
                        page.goto(f"{base}/", wait_until="networkidle")
                        composer = loc("textarea[aria-label='出行需求']")

                        def send(text: str) -> str:
                            before = loc(".thread .question").count()
                            composer.fill(text)
                            with page.expect_response(
                                lambda r: r.request.method == "POST"
                                and "/messages" in r.url
                                and (r.request.post_data_json or {}).get("content") == text
                            ) as info:
                                label("发送消息").click()
                            body = info.value.json()
                            expect(loc(".thread .question")).to_have_count(before + 1)
                            assert wait_run(api, body["run_id"])["status"] == "COMPLETED"
                            expect(label("发送消息")).to_be_visible()
                            return str(body["run_id"])

                        def latest_state() -> dict:
                            items = api.get("/api/conversations").json()["items"]
                            detail = api.get(f"/api/conversations/{items[0]['id']}").json()
                            return detail["state"]

                        def tool_names(events: list[dict]) -> list[str]:
                            return [
                                str(e["payload"].get("tool"))
                                for e in events
                                if str(e["type"]).startswith("task.")
                                and isinstance(e.get("payload"), dict)
                            ]

                        # 1. 对话规划双人往返。
                        send(PLAN_TEXT)
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        conv1 = api.get("/api/conversations").json()["items"][0]["id"]
                        focus = latest_state()["focus"]
                        plan_id = focus["active_plan"]["trip_id"]
                        assert focus["active_plan"]["revision"] == 1
                        canvas = api.get(f"/api/trips/{plan_id}").json()["canvas"]
                        leg_keys = [
                            (leg["candidate_id"], leg["seat_type"])
                            for segment in canvas["segments"] for leg in segment["legs"]
                        ]
                        assert len(leg_keys) == 2
                        inventory_before = read_inventory(db_path, leg_keys)

                        # 2. 自然语言购票 → prepare_booking 报价待确认，不生成订单/不扣库存。
                        prepare_run = send("按这个方案买往返车票")
                        prepare_events = sse_events(api, prepare_run)
                        assert "prepare_booking" in tool_names(prepare_events)
                        assert any(
                            e["type"] == "task.completed"
                            and e["payload"].get("tool") == "prepare_booking"
                            for e in prepare_events
                        )
                        answer = loc(".thread .reply").last
                        expect(answer).to_contain_text("请核对模拟购票报价")
                        expect(answer).to_contain_text("乘车人 本人、小王")
                        expect(answer).to_contain_text("共 4 张模拟车票")
                        expect(answer).to_contain_text("本地模拟")
                        expect(answer).to_contain_text("影响：")
                        expect(answer).to_contain_text("确认模拟购票")
                        assert loc(".thread").get_by_role("button", name="确认模拟购票").count() == 0
                        state1 = latest_state()
                        pending1 = state1["focus"]["working_memory"]["pending_operation"]
                        assert pending1["status"] == "PENDING" and pending1["confirmed"] is False
                        assert pending1["quote"]["ticket_count"] == 4
                        assert api.get("/api/orders").json()["items"] == []
                        assert read_inventory(db_path, leg_keys) == inventory_before

                        # 3. 明确确认 → 一单四票、库存扣减、真实 SSE 与状态同步。
                        confirm_run = send("确认模拟购票")
                        confirm_events = sse_events(api, confirm_run)
                        assert "confirm_pending_operation" in tool_names(confirm_events)
                        assert any(
                            e["type"] == "task.completed"
                            and e["payload"].get("tool") == "confirm_pending_operation"
                            for e in confirm_events
                        )
                        terminals = [e["type"] for e in confirm_events if e["type"] in {
                            "run.completed", "run.failed", "run.cancelled"
                        }]
                        assert terminals == ["run.completed"]
                        expect(loc(".thread .reply").last).to_contain_text("模拟购票已成功")
                        orders_body = api.get("/api/orders").json()
                        assert len(orders_body["items"]) == 1
                        summary = orders_body["items"][0]
                        order_id = summary["order_id"]
                        order_number = summary["order_number"]
                        detail_before = api.get(f"/api/orders/{order_id}").json()
                        assert len(detail_before["tickets"]) == 4
                        assert len(detail_before["history"]) == 1
                        assert summary["status"] == "ISSUED" and summary["ticket_count"] == 4
                        inventory_after = read_inventory(db_path, leg_keys)
                        for key in leg_keys:
                            assert inventory_after[key] == inventory_before[key] - 2
                        state2 = latest_state()
                        assert state2["focus"]["working_memory"]["pending_operation"]["status"] == "SUCCEEDED"
                        assert state2["focus"]["working_memory"]["pending_operation"]["confirmed"] is True
                        assert any(ref.get("kind") == "order" and ref.get("id") == order_id
                                   for ref in state2["result_refs"])

                        # 重复确认幂等：不新增订单/不重复扣库存。
                        send("确认模拟购票")
                        assert len(api.get("/api/orders").json()["items"]) == 1
                        assert read_inventory(db_path, leg_keys) == inventory_after

                        # 4. 订单中心：真实列表/搜索/筛选/详情/票面/历史，无假办理按钮。
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxList")).to_contain_text(order_number)
                        expect(loc(".sxList")).to_contain_text("武汉 ⇄ 上海")
                        expect(loc(".sxList")).to_contain_text("2 人")
                        expect(loc(".sxHero")).to_contain_text(order_number)
                        expect(loc(".sxHero")).to_contain_text("武汉 ⇄ 上海")
                        expect(loc(".sxTicket")).to_have_count(4)
                        first_ticket = detail_before["tickets"][0]
                        first_row = loc(".sxTicket").first
                        expect(first_row).to_contain_text(first_ticket["passenger_name"])
                        expect(first_row).to_contain_text(first_ticket["train_number"])
                        expect(first_row).to_contain_text(first_ticket["origin_station"]["name"])
                        expect(first_row).to_contain_text(first_ticket["destination_station"]["name"])
                        expect(first_row).to_contain_text(SEAT_LABELS[first_ticket["seat_type"]])
                        expect(first_row).to_contain_text("本地模拟")
                        expect(first_row).to_contain_text("已出票")
                        expect(first_row).to_contain_text(yuan(first_ticket["price_fen"]))
                        expect(loc(".sxDetail")).to_contain_text("模拟出票")
                        expect(loc(".sxDetail")).to_contain_text("4 张")
                        expect(loc(".sxDetail")).to_contain_text(yuan(summary["total_amount_fen"]))
                        expect(loc(".sxDetail")).to_contain_text("退票与改签支持对已出票票据逐张选择")
                        expect(loc(".sxRefundBox")).to_be_visible()
                        expect(loc(".sxRefundBox").get_by_role("button", name="试算退票费")
                            ).to_be_visible()
                        expect(loc(".sxChangeBox")).to_be_visible()
                        expect(loc(".sxChangeBox").get_by_role("button", name="试算改签差额")
                            ).to_be_visible()
                        assert loc(".sxDetail").get_by_role(
                            "button", name="改签", exact=True).count() == 0

                        search = label("搜索订单")
                        search.fill("小王")
                        expect(loc(".sxList button")).to_have_count(1)
                        search.fill(order_number)
                        expect(loc(".sxList button")).to_have_count(1)
                        search.fill("不存在")
                        expect(loc(".sxBox")).to_contain_text("没有匹配的订单")
                        loc(".sxBox button").click()
                        expect(loc(".sxList button")).to_have_count(1)
                        tabs = loc(".sxTabs button")
                        expect(tabs).to_have_count(3)
                        tabs.nth(2).click()
                        expect(loc(".sxBox")).to_contain_text("没有匹配的订单")
                        loc(".sxBox button").click()
                        tabs.nth(1).click()
                        expect(loc(".sxList button")).to_have_count(1)
                        tabs.nth(0).click()
                        expect(loc(".sxList button")).to_have_count(1)

                        # 5. 我的行程详情关联订单并可点击跳到订单中心定位。
                        page.get_by_title("我的行程", exact=True).click()
                        expect(loc(".trCard")).to_have_count(1)
                        loc(".trCard .trOpen").first.click()
                        expect(loc(".trDetails")).to_be_visible()
                        expect(loc(".trDetails aside")).to_contain_text("关联订单")
                        order_link = loc(".trDetails aside button").filter(has_text=order_number)
                        expect(order_link).to_be_visible()
                        order_link.click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxHero")).to_contain_text(order_number)
                        expect(loc(".sxTicket")).to_have_count(4)

                        # 6. 原计划改名/改期/删除与乘车人改名均不改变票面快照。
                        tickets_before = detail_before["tickets"]
                        renamed = api.patch(
                            f"/api/trips/{plan_id}",
                            json={"expected_revision": 1, "title": "改期后的计划"},
                        )
                        assert renamed.status_code == 200, renamed.text
                        assert api.get(f"/api/orders/{order_id}").json()["tickets"] == tickets_before
                        passengers = api.get("/api/passengers").json()["items"]
                        renamed_passenger = api.patch(
                            f"/api/passengers/{passengers[0]['id']}",
                            json={"display_name": "新名字"},
                        )
                        assert renamed_passenger.status_code == 200, renamed_passenger.text
                        assert api.get(f"/api/orders/{order_id}").json()["tickets"] == tickets_before
                        rescheduled = api.patch(
                            f"/api/trips/{plan_id}",
                            json={
                                "expected_revision": 2,
                                "changes": {
                                    "dates": [
                                        (DEPART + timedelta(days=1)).isoformat(),
                                        (RETURN + timedelta(days=1)).isoformat(),
                                    ]
                                },
                            },
                        )
                        assert rescheduled.status_code == 200, rescheduled.text
                        plan_revision = rescheduled.json()["revision"]
                        assert api.get(f"/api/orders/{order_id}").json()["tickets"] == tickets_before
                        deleted = api.delete(
                            f"/api/trips/{plan_id}", params={"expected_revision": plan_revision}
                        )
                        assert deleted.status_code == 204, deleted.text
                        assert api.get(f"/api/trips/{plan_id}").status_code == 404
                        after_delete = api.get(f"/api/orders/{order_id}").json()
                        assert after_delete["trip_id"] is None
                        assert after_delete["tickets"] == tickets_before
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxHero")).to_contain_text(order_number)

                        # 7. 过期与条件变化确认需重报（真实状态/API 路径 + 受控时间）。
                        page.locator("button.new").click()
                        send(PLAN_ONE)
                        expect(planner).to_be_visible()
                        plan2 = latest_state()["focus"]["active_plan"]["trip_id"]
                        send("帮我买票")
                        state_pending = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert state_pending["status"] == "PENDING"
                        connection = sqlite3.connect(db_path)
                        try:
                            connection.execute(
                                "UPDATE pending_operations SET expires_at = ? WHERE id = ?",
                                ("2000-01-01 00:00:00.000000", state_pending["operation_id"].replace("-", "")),
                            )
                            connection.commit()
                        finally:
                            connection.close()
                        expire_run = send("确认模拟购票")
                        expire_events = sse_events(api, expire_run)
                        assert any(
                            e["type"] == "task.failed"
                            and e["payload"].get("tool") == "confirm_pending_operation"
                            and e["payload"].get("error", {}).get("code") == "QUOTE_EXPIRED"
                            for e in expire_events
                        )
                        expect(loc(".thread .reply").last).to_contain_text("过期")
                        expired_pending = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert expired_pending["status"] == "EXPIRED"
                        assert len(api.get("/api/orders").json()["items"]) == 1

                        send("帮我买票")
                        state_requote = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert state_requote["status"] == "PENDING"
                        changed = api.patch(
                            f"/api/trips/{plan2}",
                            json={"expected_revision": 1, "title": "变更后的计划"},
                        )
                        assert changed.status_code == 200, changed.text
                        invalidated_run = send("确认模拟购票")
                        invalidated_events = sse_events(api, invalidated_run)
                        assert any(
                            e["type"] == "task.failed"
                            and e["payload"].get("tool") == "confirm_pending_operation"
                            and e["payload"].get("error", {}).get("code") == "PLAN_CHANGED"
                            for e in invalidated_events
                        )
                        expect(loc(".thread .reply").last).to_contain_text("版本已变化")
                        invalidated_pending = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert invalidated_pending["status"] == "INVALIDATED"
                        assert len(api.get("/api/orders").json()["items"]) == 1

                        # 8. 写保护/旧分支 EDIT 重放确认不执行。
                        page.locator("button.new").click()
                        send(PLAN_ONE)
                        expect(planner).to_be_visible()
                        conv3 = api.get("/api/conversations").json()["items"][0]["id"]
                        send("帮我买票")
                        pending3 = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert pending3["status"] == "PENDING"
                        harmless = api.post(
                            f"/api/conversations/{conv3}/messages",
                            json={
                                "client_message_id": "e2e-harmless",
                                "content": "看看当前方案",
                                "source": "text",
                            },
                        )
                        assert harmless.status_code == 202, harmless.text
                        assert wait_run(api, harmless.json()["run_id"])["status"] == "COMPLETED"
                        edit = api.post(
                            f"/api/conversations/{conv3}/messages/{harmless.json()['message_id']}/versions",
                            json={
                                "client_message_id": "e2e-edit-confirm",
                                "action": "EDIT",
                                "content": "确认模拟购票",
                                "source": "text",
                            },
                        )
                        assert edit.status_code == 202, edit.text
                        assert wait_run(api, edit.json()["run_id"])["status"] == "COMPLETED"
                        rejected_events = sse_events(api, edit.json()["run_id"])
                        assert "confirm_pending_operation" not in tool_names(rejected_events)
                        assert len(api.get("/api/orders").json()["items"]) == 1
                        blocked_state = api.get(f"/api/conversations/{conv3}").json()
                        assert blocked_state["state"]["focus"]["working_memory"][
                            "pending_operation"
                        ]["status"] == "PENDING"

                        # 9. 只买去程（指定行程段）：报价 2 张，确认仅出所选段票并只扣所选段库存。
                        page.locator("button.new").click()
                        send(PLAN_TEXT)
                        expect(planner).to_be_visible()
                        plan3 = latest_state()["focus"]["active_plan"]["trip_id"]
                        canvas3 = api.get(f"/api/trips/{plan3}").json()["canvas"]
                        seg_keys = {
                            segment["position"]: [
                                (leg["candidate_id"].replace("-", "").lower(), leg["seat_type"])
                                for leg in segment["legs"]
                            ]
                            for segment in canvas3["segments"]
                        }
                        seg_before = read_inventory(db_path, seg_keys[1] + seg_keys[2])
                        send("只买去程的票")
                        seg_pending = latest_state()["focus"]["working_memory"]["pending_operation"]
                        assert seg_pending["status"] == "PENDING"
                        assert seg_pending["quote"]["ticket_count"] == 2
                        assert seg_pending["quote"]["segment_positions"] == [1]
                        seg_answer = loc(".thread .reply").last
                        expect(seg_answer).to_contain_text("共 2 张模拟车票")
                        seg_confirm = send("确认模拟购票")
                        assert "confirm_pending_operation" in tool_names(sse_events(api, seg_confirm))
                        seg_orders = api.get("/api/orders").json()["items"]
                        assert len(seg_orders) == 2
                        seg_order = next(item for item in seg_orders if item["order_id"] != order_id)
                        assert seg_order["ticket_count"] == 2
                        assert seg_order["total_amount_fen"] == seg_pending["quote"]["total_amount_fen"]
                        seg_detail = api.get(f"/api/orders/{seg_order['order_id']}").json()
                        assert len(seg_detail["tickets"]) == 2
                        assert {item["segment_position"] for item in seg_detail["tickets"]} == {1}
                        seg_after = read_inventory(db_path, seg_keys[1] + seg_keys[2])
                        for key in seg_keys[1]:
                            assert seg_after[key] == (seg_before[key] or 0) - 2
                        for key in seg_keys[2]:
                            assert seg_after[key] == seg_before[key]

                        assert db_path.exists()
                        assert not errors, errors
                        print(
                            "OK: formal orders real backend dialogue quote/confirm SSE, one order four tickets, "
                            "inventory deduction, idempotent confirm, order center list/search/filter/detail/"
                            "tickets/history, trip detail order link jump, snapshot immutable after plan rename/"
                            "reschedule/delete and passenger rename, expiry/condition invalidation re-quote, "
                            "write-guard branch replay blocked, selected outbound segment only two tickets and selected segment inventory"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
