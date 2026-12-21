from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta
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
from app.rag.importer import import_knowledge  # noqa: E402
from app.railway.seed import seed_simulated_railway  # noqa: E402

TODAY = datetime.now(SHANGHAI_TZ).date()
DEPART = TODAY + timedelta(days=3)
RETURN = TODAY + timedelta(days=4)
PLAN_TEXT = (
    f"帮我规划两个人从武汉到上海往返，{DEPART.isoformat()}出发，"
    f"{RETURN.isoformat()}返程，总预算2000元"
)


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
        summary = import_knowledge(ROOT / "data" / "knowledge", database)
        assert summary.ok, summary
    finally:
        database.dispose()


def wait_run(api: httpx.Client, run_id: str, timeout: float = 20.0) -> dict:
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


def read_inventory(db_path: Path, keys: list[tuple[str, str]]) -> dict[tuple[str, str], int]:
    connection = sqlite3.connect(db_path)
    try:
        result: dict[tuple[str, str], int] = {}
        for service_id, seat_type in keys:
            normalized = service_id.replace("-", "").lower()
            row = connection.execute(
                "SELECT remaining FROM simulated_inventory WHERE service_id = ? AND seat_type = ?",
                (normalized, seat_type),
            ).fetchone()
            assert row is not None, (service_id, seat_type)
            result[(normalized, seat_type)] = int(row[0])
        return result
    finally:
        connection.close()


def norm_inventory(items: dict[tuple[str, str], int]) -> dict[tuple[str, str], int]:
    return {(key[0].replace("-", "").lower(), key[1]): value for key, value in items.items()}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w11-refund-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, _model_state):
            with _running_service(tmp_path, mock_base_url, seed=_seed) as (base, db_path, _log):
                with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
                        )
                        page.set_default_timeout(20000)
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

                        # 1. 规划双人往返并记录购买前库存。
                        send(PLAN_TEXT)
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        plan_id = latest_state()["focus"]["active_plan"]["trip_id"]
                        canvas = api.get(f"/api/trips/{plan_id}").json()["canvas"]
                        leg_keys = [
                            (leg["candidate_id"], leg["seat_type"])
                            for segment in canvas["segments"] for leg in segment["legs"]
                        ]
                        assert len(leg_keys) == 2
                        inventory_initial = norm_inventory(read_inventory(db_path, leg_keys))

                        # 2. 对话购票生成一单四票。
                        send("按这个方案买往返车票")
                        send("确认模拟购票")
                        orders = api.get("/api/orders").json()["items"]
                        assert len(orders) == 1 and orders[0]["ticket_count"] == 4
                        order_id = orders[0]["order_id"]
                        order_number = orders[0]["order_number"]
                        detail_before = api.get(f"/api/orders/{order_id}").json()
                        assert detail_before["status"] == "ISSUED"
                        assert len(detail_before["history"]) == 1
                        target = next(
                            item for item in detail_before["tickets"]
                            if item["passenger_name"] == "小王" and item["segment_position"] == 2
                        )
                        other_ids = {
                            item["ticket_id"] for item in detail_before["tickets"]
                            if item["ticket_id"] != target["ticket_id"]
                        }
                        inventory_after_buy = norm_inventory(read_inventory(db_path, leg_keys))
                        for key, value in inventory_initial.items():
                            assert inventory_after_buy[key] == value - 2
                        target_inventory_key = (
                            target["candidate_id"].replace("-", "").lower(),
                            target["seat_type"],
                        )

                        # 3. 正式订单中心：逐票选择 → 只读试算展示费用与影响，不改业务数据。
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxTicket")).to_have_count(4)
                        expect(loc(".sxRefundBox")).to_be_visible()
                        expect(loc(".sxRefundBox")).to_contain_text("仅对所选已出票票据办理")
                        label("选择退票 小王 第2段 区间1").check()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/orders/{order_id}/refund-estimate" in r.url
                        ) as estimate_response:
                            loc(".sxRefundBox").get_by_role("button", name="试算退票费").click()
                        assert estimate_response.value.status == 200
                        estimate_box = loc(".sxRefundBox [aria-label='退票试算结果']")
                        expect(estimate_box).to_be_visible()
                        expect(estimate_box).to_contain_text("仅试算，未提交退票")
                        expect(estimate_box).to_contain_text("12306-window-refund@2026-12-20#qa-5")
                        expect(estimate_box).to_contain_text("手续费")
                        expect(estimate_box).to_contain_text("应退")
                        expect(estimate_box).to_contain_text("影响")
                        expect(estimate_box).to_contain_text("确认退票")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_before
                        assert norm_inventory(read_inventory(db_path, leg_keys)) == inventory_after_buy

                        # 4. 提交退票申请：经标准会话路径生成 PENDING REFUND 待办，仍不改票/库存。
                        loc(".sxRefundBox").get_by_role("button", name="提交退票申请").click()
                        pending_box = loc(".sxRefundBox [aria-label='待确认退票报价']")
                        expect(pending_box).to_be_visible()
                        expect(pending_box).to_contain_text("待确认退票报价")
                        expect(pending_box).to_contain_text("手续费")
                        expect(pending_box).to_contain_text("应退")
                        expect(pending_box).to_contain_text("确认退票")
                        conversations = api.get("/api/conversations").json()["items"]
                        refund_conversation = next(
                            item for item in conversations
                            if item["title"] == f"订单退票 {order_number}"
                        )
                        refund_conv_id = refund_conversation["id"]
                        refund_state = api.get(f"/api/conversations/{refund_conv_id}").json()["state"]
                        pending_op = refund_state["focus"]["working_memory"]["pending_operation"]
                        assert pending_op["operation_type"] == "REFUND"
                        assert pending_op["status"] == "PENDING"
                        assert pending_op["targets"] == [target["ticket_id"]]
                        assert pending_op["quote"]["fee_rule_version"] == (
                            "12306-window-refund@2026-12-20#qa-5"
                        )
                        assert api.get(f"/api/orders/{order_id}").json() == detail_before
                        assert norm_inventory(read_inventory(db_path, leg_keys)) == inventory_after_buy

                        # 5. 明确文字确认门控：错误文字不可发送；输入“确认退票”经会话确认处理器办理。
                        confirm_input = label("确认退票文字")
                        send_button = pending_box.get_by_role("button", name="发送确认")
                        expect(send_button).to_be_disabled()
                        confirm_input.fill("确认")
                        expect(send_button).to_be_disabled()
                        confirm_input.fill("确认退票")
                        expect(send_button).to_be_enabled()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/conversations/{refund_conv_id}/messages" in r.url
                        ) as confirm_response:
                            send_button.click()
                        confirm_body = confirm_response.value.json()
                        assert wait_run(api, confirm_body["run_id"])["status"] == "COMPLETED"
                        expect(loc(".sxRefundBox p[aria-live='polite']")).to_contain_text("退票已办理")
                        expect(loc(".sxRefundBox [aria-label='待确认退票报价']")).to_have_count(0)
                        detail_after_partial = api.get(f"/api/orders/{order_id}").json()
                        assert detail_after_partial["status"] == "PARTIALLY_REFUNDED"
                        statuses = {
                            item["ticket_id"]: item["status"] for item in detail_after_partial["tickets"]
                        }
                        assert statuses[target["ticket_id"]] == "REFUNDED"
                        assert all(statuses[ticket_id_value] == "ISSUED" for ticket_id_value in other_ids)
                        history = detail_after_partial["history"]
                        assert [event["event_type"] for event in history] == [
                            "BOOKING_ISSUED", "REFUND_SUCCEEDED",
                        ]
                        assert history[-1]["ticket_ids"] == [target["ticket_id"]]
                        assert history[-1]["amount_fen"] == pending_op["quote"]["total_amount_fen"]
                        inventory_after_partial = norm_inventory(read_inventory(db_path, leg_keys))
                        for key, value in inventory_after_buy.items():
                            assert inventory_after_partial[key] == (
                                value + 1 if key == target_inventory_key else value
                            )
                        expect(loc(".sxTicket").filter(has_text="小王")
                            .filter(has_text="第 2 段")).to_contain_text("已退票")
                        expect(loc(".sxTicket").filter(has_text="本人")
                            .filter(has_text="第 1 段")).to_contain_text("已出票")
                        expect(loc(".sxDetail")).to_contain_text("模拟退票")
                        expect(loc(".sxDetail")).to_contain_text("部分退票")

                        # 6. 刷新后票态与退票历史一致。
                        page.reload(wait_until="networkidle")
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxTicket")).to_have_count(4)
                        expect(loc(".sxDetail")).to_contain_text("部分退票")
                        expect(loc(".sxDetail")).to_contain_text("模拟退票")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_after_partial

                        # 7. 再退其余三张：全退后订单 REFUNDED，库存恢复到购买前。
                        for ticket in detail_before["tickets"]:
                            if ticket["ticket_id"] == target["ticket_id"]:
                                continue
                            label(
                                f"选择退票 {ticket['passenger_name']} 第{ticket['segment_position']}段 "
                                f"区间{ticket['leg_position']}"
                            ).check()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/orders/{order_id}/refund-estimate" in r.url
                        ):
                            loc(".sxRefundBox").get_by_role("button", name="试算退票费").click()
                        expect(loc(".sxRefundBox [aria-label='退票试算结果']")
                            ).to_contain_text("应退合计")
                        loc(".sxRefundBox").get_by_role("button", name="提交退票申请").click()
                        expect(loc(".sxRefundBox [aria-label='待确认退票报价']")).to_be_visible()
                        conversations = api.get("/api/conversations").json()["items"]
                        full_conversation = next(
                            item for item in conversations
                            if item["title"] == f"订单退票 {order_number}"
                            and item["id"] != refund_conv_id
                        )
                        full_conv_id = full_conversation["id"]
                        full_input = label("确认退票文字")
                        full_box = loc(".sxRefundBox [aria-label='待确认退票报价']")
                        expect(full_box.get_by_role("button", name="发送确认")).to_be_disabled()
                        full_input.fill("确认退票")
                        expect(full_box.get_by_role("button", name="发送确认")).to_be_enabled()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/conversations/{full_conv_id}/messages" in r.url
                        ) as full_confirm:
                            full_box.get_by_role("button", name="发送确认").click()
                        full_run = wait_run(api, full_confirm.value.json()["run_id"])
                        assert full_run["status"] == "COMPLETED"
                        expect(loc(".sxRefundBox p[aria-live='polite']")).to_contain_text("退票已办理")
                        detail_full = api.get(f"/api/orders/{order_id}").json()
                        assert detail_full["status"] == "REFUNDED"
                        assert all(item["status"] == "REFUNDED" for item in detail_full["tickets"])
                        assert [event["event_type"] for event in detail_full["history"]] == [
                            "BOOKING_ISSUED", "REFUND_SUCCEEDED", "REFUND_SUCCEEDED",
                        ]
                        expect(loc(".sxDetail")).to_contain_text("已退票")
                        inventory_full = norm_inventory(read_inventory(db_path, leg_keys))
                        assert inventory_full == inventory_initial
                        # 全退后没有可退票入口，且改签入口仍不存在。
                        expect(loc(".sxRefundBox")).to_contain_text("当前没有可退的已出票票据")
                        assert loc(".sxDetail").get_by_role("button", name="改签", exact=True).count() == 0

                        assert not errors, errors
                        print(
                            "OK: formal order-center refund real backend read-only estimate, "
                            "per-ticket/segment selection, conversation prepare PENDING, exact-text "
                            "confirmation guard, confirm processor partial refund one ticket only, "
                            "inventory restore, history/refresh consistency, full refund restores all inventory"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
