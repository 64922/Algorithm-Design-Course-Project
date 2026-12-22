from __future__ import annotations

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
    with tempfile.TemporaryDirectory(prefix="railmind-w12-change-") as temp_dir:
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
                        target = next(
                            item for item in detail_before["tickets"]
                            if item["passenger_name"] == "小王" and item["segment_position"] == 2
                        )
                        other_by_id = {
                            item["ticket_id"]: item
                            for item in detail_before["tickets"]
                            if item["ticket_id"] != target["ticket_id"]
                        }
                        inventory_after_buy = norm_inventory(read_inventory(db_path, leg_keys))
                        old_inventory_key = (
                            target["candidate_id"].replace("-", "").lower(),
                            target["seat_type"],
                        )
                        candidates_response = api.get(
                            f"/api/orders/{order_id}/change-candidates",
                            params={"ticket_id": target["ticket_id"]},
                        )
                        assert candidates_response.status_code == 200, candidates_response.text
                        candidate_items = candidates_response.json()["items"]
                        old_departure = datetime.fromisoformat(target["departure_at"])
                        candidate = next(
                            item for item in candidate_items
                            if datetime.fromisoformat(item["departure_at"]) > old_departure
                            and item["candidate_id"] != target["candidate_id"]
                        )
                        new_inventory_key = (
                            candidate["candidate_id"].replace("-", "").lower(),
                            candidate["seat_type"],
                        )

                        # 3. 正式订单中心：选择票 → 选择确切替代车次 → 只读试算，不改业务数据。
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxTicket")).to_have_count(4)
                        expect(loc(".sxChangeBox")).to_be_visible()
                        label("选择改签 小王 第2段 区间1").check()
                        select = label("选择替代车次 小王 第2段 区间1")
                        expect(select).to_be_enabled()
                        select.select_option(f"{candidate['candidate_id']}|{candidate['seat_type']}")
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/orders/{order_id}/change-estimate" in r.url
                        ) as estimate_response:
                            loc(".sxChangeBox").get_by_role("button", name="试算改签差额").click()
                        assert estimate_response.value.status == 200
                        estimate_box = loc(".sxChangeBox [aria-label='改签试算结果']")
                        expect(estimate_box).to_be_visible()
                        expect(estimate_box).to_contain_text("仅试算，未提交改签")
                        expect(estimate_box).to_contain_text("12306-window-endorse@2026-12-20#qa-9")
                        expect(estimate_box).to_contain_text("原票")
                        expect(estimate_box).to_contain_text("新票")
                        expect(estimate_box).to_contain_text("手续费")
                        expect(estimate_box).to_contain_text("改签手续费")
                        expect(estimate_box).to_contain_text("差额退票费")
                        expect(estimate_box).to_contain_text("差额退票费规则")
                        expect(estimate_box).to_contain_text("价差")
                        expect(estimate_box).to_contain_text("结算")
                        expect(estimate_box).to_contain_text("确认改签")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_before
                        assert norm_inventory(read_inventory(db_path, leg_keys)) == inventory_after_buy

                        # 4. 提交改签申请：经标准会话路径生成 PENDING CHANGE 待办，仍不改票/库存。
                        loc(".sxChangeBox").get_by_role("button", name="提交改签申请").click()
                        pending_box = loc(".sxChangeBox [aria-label='待确认改签报价']")
                        expect(pending_box).to_be_visible()
                        expect(pending_box).to_contain_text("待确认改签报价")
                        expect(pending_box).to_contain_text("手续费")
                        expect(pending_box).to_contain_text("改签手续费")
                        expect(pending_box).to_contain_text("差额退票费")
                        expect(pending_box).to_contain_text("差额退票费规则")
                        expect(pending_box).to_contain_text("结算")
                        expect(pending_box).to_contain_text("确认改签")
                        conversations = api.get("/api/conversations").json()["items"]
                        change_conversation = next(
                            item for item in conversations
                            if item["title"] == f"订单改签 {order_number}"
                        )
                        conv_id = change_conversation["id"]
                        state = api.get(f"/api/conversations/{conv_id}").json()["state"]
                        pending_op = state["focus"]["working_memory"]["pending_operation"]
                        assert pending_op["operation_type"] == "CHANGE"
                        assert pending_op["status"] == "PENDING"
                        assert pending_op["targets"] == [target["ticket_id"]]
                        assert pending_op["quote"]["quote_type"] == "CHANGE"
                        assert pending_op["quote"]["fee_rule_version"] == (
                            "12306-window-endorse@2026-12-20#qa-9"
                        )
                        assert pending_op["quote"]["total_amount_fen"] == abs(
                            pending_op["quote"]["difference_fen"]
                        )
                        assert api.get(f"/api/orders/{order_id}").json() == detail_before
                        assert norm_inventory(read_inventory(db_path, leg_keys)) == inventory_after_buy

                        # 5. 明确文字确认门控：错误文字不可发送；输入“确认改签”经确认处理器办理。
                        confirm_input = label("确认改签文字")
                        send_button = pending_box.get_by_role("button", name="发送确认")
                        expect(send_button).to_be_disabled()
                        confirm_input.fill("确认")
                        expect(send_button).to_be_disabled()
                        confirm_input.fill("确认改签")
                        expect(send_button).to_be_enabled()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/conversations/{conv_id}/messages" in r.url
                        ) as confirm_response:
                            send_button.click()
                        confirm_body = confirm_response.value.json()
                        assert wait_run(api, confirm_body["run_id"])["status"] == "COMPLETED"
                        expect(loc(".sxChangeBox p[aria-live='polite']")).to_contain_text("改签已办理")
                        expect(loc(".sxChangeBox [aria-label='待确认改签报价']")).to_have_count(0)
                        detail_after = api.get(f"/api/orders/{order_id}").json()
                        assert detail_after["status"] == "ISSUED"
                        assert detail_after["ticket_count"] == 4
                        assert len(detail_after["tickets"]) == 5
                        statuses = {
                            item["ticket_id"]: item["status"] for item in detail_after["tickets"]
                        }
                        assert statuses[target["ticket_id"]] == "CHANGED"
                        new_ticket = next(
                            item for item in detail_after["tickets"]
                            if item["replaces_ticket_id"] == target["ticket_id"]
                        )
                        assert new_ticket["status"] == "ISSUED"
                        assert new_ticket["candidate_id"] == candidate["candidate_id"]
                        assert new_ticket["train_number"] == candidate["train_number"]
                        assert new_ticket["seat_type"] == candidate["seat_type"]
                        assert new_ticket["price_fen"] == candidate["price_fen"]
                        for ticket_id_value, original in other_by_id.items():
                            assert statuses[ticket_id_value] == "ISSUED"
                            after = next(
                                item for item in detail_after["tickets"]
                                if item["ticket_id"] == ticket_id_value
                            )
                            assert after["price_fen"] == original["price_fen"]
                            assert after["candidate_id"] == original["candidate_id"]
                            assert after["train_number"] == original["train_number"]
                        history = detail_after["history"]
                        assert [event["event_type"] for event in history] == [
                            "BOOKING_ISSUED", "CHANGE_SUCCEEDED",
                        ]
                        assert set(history[-1]["ticket_ids"]) == {
                            target["ticket_id"], new_ticket["ticket_id"],
                        }
                        inventory_after = norm_inventory(read_inventory(db_path, leg_keys))
                        for key, value in inventory_after_buy.items():
                            if key == old_inventory_key:
                                assert inventory_after[key] == value + 1
                            elif key == new_inventory_key:
                                assert inventory_after[key] == value - 1
                            else:
                                assert inventory_after[key] == value
                        expect(loc(".sxTicket").filter(has_text="小王")
                            .filter(has_text="第 2 段").filter(has_text="已改签")).to_have_count(1)
                        expect(loc(".sxTicket").filter(has_text="小王")
                            .filter(has_text="第 2 段").filter(has_text="已出票")).to_have_count(1)
                        expect(loc(".sxTicket").filter(has_text="本人")
                            .filter(has_text="第 1 段")).to_contain_text("已出票")
                        expect(loc(".sxDetail")).to_contain_text("模拟改签")

                        # 6. 刷新后旧票/新票/历史一致，且其他票不变。
                        page.reload(wait_until="networkidle")
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxTicket")).to_have_count(5)
                        expect(loc(".sxDetail")).to_contain_text("模拟改签")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_after

                        assert not errors, errors
                        print(
                            "OK: formal order-center change real backend per-ticket read-only candidates "
                            "and estimate, fee breakdown with diff refund rule, exact alternative train "
                            "binding, conversation prepare PENDING, "
                            "exact-text confirmation guard, confirm processor old CHANGED + linked new "
                            "ISSUED ticket, other tickets unchanged, inventory net delta, history/refresh consistent"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
