from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from datetime import time as datetime_time
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from streaming_mock import _mock_openai, _running_service

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.core.time import SHANGHAI_TZ  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.build_index import build_knowledge_index  # noqa: E402
from app.rag.importer import DEFAULT_SOURCE_DIR, import_knowledge  # noqa: E402
from app.railway.models import (  # noqa: E402
    SimulatedInventory,
    SimulatedService,
    Station,
)
from app.railway.seed import seed_simulated_railway  # noqa: E402
from rag_retrieval_support import HashingEncoder  # noqa: E402

PLAN_TEXT = (
    "帮我规划两个人从武汉到上海往返，2027-01-08出发，2027-01-09返程，总预算1500元"
)


def _install_fixed_services(session: Session) -> None:
    """以受控固定票面替换本地种子车次：336／281／369 元，2 人往返 1344／1124／1476 元。"""

    session.execute(delete(SimulatedInventory))
    session.execute(delete(SimulatedService))
    origin = session.scalar(select(Station).where(Station.station_code == "WHN"))
    destination = session.scalar(select(Station).where(Station.station_code == "AOH"))
    assert origin is not None and destination is not None
    specs = (
        ("G1336", 33600, 3),
        ("G1281", 28100, 6),
        ("G1369", 36900, 2),
    )
    for day in (date(2027, 1, 8), date(2027, 1, 9), date(2027, 1, 10)):
        departure = datetime.combine(
            day, datetime_time(8, 0), tzinfo=SHANGHAI_TZ
        ).astimezone(UTC)
        for start, end in ((origin, destination), (destination, origin)):
            for train_number, price_fen, hours in specs:
                service_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"railmind:w14-fixed:{day}:{train_number}:"
                    f"{start.station_code}:{end.station_code}",
                )
                service = SimulatedService(
                    id=service_id,
                    train_number=train_number,
                    origin_station_id=start.id,
                    destination_station_id=end.id,
                    departure_at=departure,
                    arrival_at=departure + timedelta(hours=hours),
                    stops=None,
                )
                service.inventory_rows = [
                    SimulatedInventory(
                        id=uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"railmind:w14-fixed-inventory:{service_id}",
                        ),
                        seat_type="SECOND_CLASS",
                        capacity=20,
                        remaining=20,
                        price_fen=price_fen,
                    )
                ]
                session.add(service)


def _seed(database_url: str, index_dir: Path) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok, summary
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=date(2027, 1, 8),
                end_date=date(2027, 1, 10),
            )
            _install_fixed_services(session)
        build_knowledge_index(database, index_dir, HashingEncoder())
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


def read_inventory(
    db_path: Path, keys: list[tuple[str, str]]
) -> dict[tuple[str, str], int]:
    connection = sqlite3.connect(db_path)
    try:
        result: dict[tuple[str, str], int] = {}
        for service_id, seat_type in keys:
            normalized = service_id.replace("-", "").lower()
            row = connection.execute(
                "SELECT remaining FROM simulated_inventory "
                "WHERE service_id = ? AND seat_type = ?",
                (normalized, seat_type),
            ).fetchone()
            assert row is not None, (service_id, seat_type)
            result[(normalized, seat_type)] = int(row[0])
        return result
    finally:
        connection.close()


def _trains(plan: dict) -> list[list[str]]:
    segments = sorted(plan["segments"], key=lambda item: item["position"])
    return [
        [
            leg["service_snapshot"]["train_number"]
            for leg in sorted(segment["legs"], key=lambda item: item["position"])
        ]
        for segment in segments
    ]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w14-") as temp_dir:
        tmp_path = Path(temp_dir)
        index_dir = tmp_path / "knowledge-index"
        with _mock_openai() as (mock_base_url, _model_state):
            with _running_service(
                tmp_path,
                mock_base_url,
                seed=lambda database_url: _seed(database_url, index_dir),
                knowledge_index_dir=index_dir,
            ) as (base, db_path, _log):
                with httpx.Client(
                    base_url=base, timeout=30.0, trust_env=False
                ) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900},
                            reduced_motion="reduce",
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
                                and (r.request.post_data_json or {}).get("content")
                                == text
                            ) as info:
                                label("发送消息").click()
                            body = info.value.json()
                            expect(loc(".thread .question")).to_have_count(before + 1)
                            run = wait_run(api, body["run_id"])
                            assert run["status"] == "COMPLETED", run
                            expect(label("发送消息")).to_be_visible()
                            return str(body["run_id"])

                        def latest_conversation() -> tuple[str, dict]:
                            items = api.get("/api/conversations").json()["items"]
                            conversation_id = str(items[0]["id"])
                            detail = api.get(f"/api/conversations/{conversation_id}")
                            assert detail.status_code == 200, detail.text
                            return conversation_id, detail.json()["state"]

                        def toast(text: str) -> None:
                            expect(loc("[role='status']").last).to_contain_text(text)

                        # 1. 清新数据库规划双人武汉往返，总预算 1500 元。
                        send(PLAN_TEXT)
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        conversation_id, state1 = latest_conversation()
                        plan_id = state1["focus"]["active_plan"]["trip_id"]
                        assert state1["focus"]["active_plan"]["revision"] == 1
                        canvas1 = state1["focus"]["last_canvas"]
                        assert canvas1["total_price_fen"] == 134400
                        assert len(canvas1["comparison"]["options"]) == 3
                        options = canvas1["comparison"]["options"]
                        assert {item["total_price_fen"] for item in options} == {
                            134400,
                            112400,
                            147600,
                        }
                        expect(loc(".prDock b")).to_have_text("¥1344")
                        assert api.get("/api/orders").json()["items"] == []

                        # 2. 方案对比中组合第一套去程与第二套返程并采用：
                        #    ¥1344 去程 + ¥1124 返程 = ¥1234。
                        combo_total = 0
                        for position, option in ((0, options[0]), (1, options[1])):
                            segment = next(
                                item
                                for item in option["segments"]
                                if item["position"] == position + 1
                            )
                            combo_total += (
                                sum(leg["price_fen"] for leg in segment["legs"]) * 2
                            )
                        assert combo_total == 123400
                        loc(".prDock button[title='对比方案']").click()
                        cp = loc("aside.cp.cpC")
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(3)
                        expect(cp).to_contain_text("¥1344")
                        expect(cp).to_contain_text("¥1124")
                        expect(cp).to_contain_text("¥1476")
                        composer.fill("第一套去程和第二套返程组合")
                        label("发送消息").click()
                        expect(cp.locator(".cpDock")).to_be_visible()
                        expect(cp.locator(".cpDock")).to_contain_text("¥1234")
                        with page.expect_request(
                            lambda req: req.method == "PATCH"
                            and f"/api/trips/{plan_id}" in req.url
                        ):
                            cp.locator(".cpDock button.primary").click()
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 2")
                        expect(loc(".prDock b")).to_have_text("¥1234")
                        state2 = latest_conversation()[1]
                        canvas2 = state2["focus"]["last_canvas"]
                        assert state2["focus"]["active_plan"]["revision"] == 2
                        assert canvas2["total_price_fen"] == combo_total
                        combined_plan = api.get(f"/api/trips/{plan_id}").json()["plan"]
                        assert _trains(combined_plan) == [
                            [options[0]["segments"][0]["legs"][0]["train_number"]],
                            [options[1]["segments"][1]["legs"][0]["train_number"]],
                        ]

                        # 3. 插问学生票政策与追问，画布和计划保持不变。
                        send("学生优惠票怎么买？")
                        reply = loc(".thread .reply").last
                        expect(reply).to_contain_text("根据官方资料")
                        citation = reply.locator(".ref").first
                        expect(citation).to_be_visible()
                        expect(planner).to_be_visible()
                        citation.click()
                        reader = loc("aside.reader[aria-label='来源阅读']")
                        expect(reader).to_be_visible()
                        reader.get_by_role("button", name="关闭来源").click()
                        expect(planner).to_be_visible()
                        send("那毕业生呢？")
                        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
                        messages = api.get(
                            f"/api/conversations/{conversation_id}/messages"
                        ).json()["items"]
                        follow_citation = messages[-1]["citations"][0]
                        assert follow_citation["version"] == "2026-12-20"
                        assert "毕业生" in follow_citation["excerpt"]
                        after_policy = latest_conversation()[1]
                        assert after_policy["focus"]["active_plan"]["revision"] == 2
                        assert after_policy["focus"]["last_canvas"] == canvas2
                        assert api.get("/api/orders").json()["items"] == []

                        # 4. 保存计划并从我的行程明确续编。
                        loc(".prDock .prPrimary").click()
                        save_dialog = page.get_by_role("dialog")
                        expect(save_dialog).to_be_visible()
                        expect(save_dialog).to_contain_text("保存行程")
                        with page.expect_response(
                            lambda r: r.request.method == "PATCH"
                            and f"/api/trips/{plan_id}" in r.url
                        ) as save_response:
                            save_dialog.get_by_role("button", name="更新原计划").click()
                        assert save_response.value.status == 200
                        toast("已保存")
                        expect(loc(".prDock .prPrimary")).to_have_text("已保存")
                        saved = api.get(f"/api/trips/{plan_id}").json()
                        assert saved["plan"]["status"] == "SAVED"
                        assert saved["revision"] == 3
                        page.get_by_title("我的行程", exact=True).click()
                        expect(loc(".trPage")).to_be_visible()
                        cards = loc(".trCard")
                        expect(cards).to_have_count(1)
                        cards.first.get_by_role("button", name="继续规划").click()
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 3")
                        resumed_id, resumed_state = latest_conversation()
                        assert resumed_id != conversation_id
                        assert resumed_state["focus"]["active_plan"] == {
                            "trip_id": plan_id,
                            "revision": 3,
                        }

                        # 5. 续编修改返程（仅返程变化），随后对话购票一单四票。
                        saved_canvas = saved["canvas"]
                        send("把返程改到2027-01-10")
                        expect(planner).to_be_visible()
                        state3 = latest_conversation()[1]
                        assert state3["focus"]["active_plan"]["revision"] == 4
                        canvas3 = state3["focus"]["last_canvas"]
                        old_outbound = saved_canvas["segments"][0]["legs"][0]
                        new_outbound = canvas3["segments"][0]["legs"][0]
                        old_return = saved_canvas["segments"][1]["legs"][0]
                        new_return = canvas3["segments"][1]["legs"][0]
                        assert new_outbound["candidate_id"] == old_outbound["candidate_id"]
                        assert new_return["candidate_id"] != old_return["candidate_id"]
                        modified_plan = api.get(f"/api/trips/{plan_id}").json()["plan"]
                        assert [
                            segment["constraints"]["departure_date"]
                            for segment in sorted(
                                modified_plan["segments"],
                                key=lambda item: item["position"],
                            )
                        ] == ["2027-01-08", "2027-01-10"]
                        leg_keys = [
                            (leg["candidate_id"], leg["seat_type"])
                            for segment in canvas3["segments"]
                            for leg in segment["legs"]
                        ]
                        assert len(leg_keys) == 2
                        inventory_before = read_inventory(db_path, leg_keys)

                        send("按这个方案买往返车票")
                        expect(loc(".thread .reply").last).to_contain_text(
                            "请核对模拟购票报价"
                        )
                        pending_state = latest_conversation()[1]
                        pending = pending_state["focus"]["working_memory"][
                            "pending_operation"
                        ]
                        assert pending["status"] == "PENDING"
                        assert pending["quote"]["ticket_count"] == 4
                        assert api.get("/api/orders").json()["items"] == []
                        inventory_after_prepare = read_inventory(db_path, leg_keys)

                        send("确认模拟购票")
                        expect(loc(".thread .reply").last).to_contain_text(
                            "模拟购票已成功"
                        )
                        orders = api.get("/api/orders").json()["items"]
                        assert len(orders) == 1 and orders[0]["ticket_count"] == 4
                        order_id = orders[0]["order_id"]
                        order_number = orders[0]["order_number"]
                        detail_before = api.get(f"/api/orders/{order_id}").json()
                        assert detail_before["status"] == "ISSUED"
                        assert len(detail_before["tickets"]) == 4
                        assert len(detail_before["history"]) == 1
                        inventory_after_buy = read_inventory(db_path, leg_keys)
                        for key in inventory_after_buy:
                            assert inventory_after_buy[key] == inventory_after_prepare[key] - 2
                            assert inventory_before[key] - inventory_after_buy[key] == 2

                        # 6. 订单中心单退小王返程，其他三张票保持原状。
                        target = next(
                            item
                            for item in detail_before["tickets"]
                            if item["passenger_name"] == "小王"
                            and item["segment_position"] == 2
                        )
                        others = {
                            item["ticket_id"]: item
                            for item in detail_before["tickets"]
                            if item["ticket_id"] != target["ticket_id"]
                        }
                        target_key = (
                            target["candidate_id"].replace("-", "").lower(),
                            target["seat_type"],
                        )
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxTicket")).to_have_count(4)
                        label("选择退票 小王 第2段 区间1").check()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/orders/{order_id}/refund-estimate" in r.url
                        ) as estimate_response:
                            loc(".sxRefundBox").get_by_role(
                                "button", name="试算退票费"
                            ).click()
                        assert estimate_response.value.status == 200
                        estimate_box = loc(".sxRefundBox [aria-label='退票试算结果']")
                        expect(estimate_box).to_be_visible()
                        expect(estimate_box).to_contain_text("仅试算，未提交退票")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_before
                        assert read_inventory(db_path, leg_keys) == inventory_after_buy

                        loc(".sxRefundBox").get_by_role(
                            "button", name="提交退票申请"
                        ).click()
                        pending_box = loc(
                            ".sxRefundBox [aria-label='待确认退票报价']"
                        )
                        expect(pending_box).to_be_visible()
                        conversations = api.get("/api/conversations").json()["items"]
                        refund_conversation = next(
                            item
                            for item in conversations
                            if item["title"] == f"订单退票 {order_number}"
                        )
                        confirm_input = label("确认退票文字")
                        send_button = pending_box.get_by_role("button", name="发送确认")
                        expect(send_button).to_be_disabled()
                        confirm_input.fill("确认退票")
                        expect(send_button).to_be_enabled()
                        with page.expect_response(
                            lambda r: r.request.method == "POST"
                            and f"/api/conversations/{refund_conversation['id']}/messages"
                            in r.url
                        ) as confirm_response:
                            send_button.click()
                        assert (
                            wait_run(api, confirm_response.value.json()["run_id"])[
                                "status"
                            ]
                            == "COMPLETED"
                        )
                        expect(loc(".sxRefundBox p[aria-live='polite']")).to_contain_text(
                            "退票已办理"
                        )
                        detail_after = api.get(f"/api/orders/{order_id}").json()
                        assert detail_after["status"] == "PARTIALLY_REFUNDED"
                        statuses = {
                            item["ticket_id"]: item["status"]
                            for item in detail_after["tickets"]
                        }
                        assert statuses[target["ticket_id"]] == "REFUNDED"
                        for ticket_id, before in others.items():
                            assert statuses[ticket_id] == "ISSUED"
                            after = next(
                                item
                                for item in detail_after["tickets"]
                                if item["ticket_id"] == ticket_id
                            )
                            assert after == before
                        assert [
                            event["event_type"] for event in detail_after["history"]
                        ] == ["BOOKING_ISSUED", "REFUND_SUCCEEDED"]
                        inventory_after_refund = read_inventory(db_path, leg_keys)
                        for key, value in inventory_after_buy.items():
                            assert inventory_after_refund[key] == (
                                value + 1 if key == target_key else value
                            )
                        expect(loc(".sxTicket").filter(has_text="小王")
                            .filter(has_text="第 2 段")).to_contain_text("已退票")
                        expect(loc(".sxDetail")).to_contain_text("部分退票")

                        page.reload(wait_until="networkidle")
                        page.get_by_title("订单中心", exact=True).click()
                        expect(loc(".sx")).to_be_visible()
                        expect(loc(".sxList button")).to_have_count(1)
                        expect(loc(".sxTicket")).to_have_count(4)
                        expect(loc(".sxDetail")).to_contain_text("部分退票")
                        assert api.get(f"/api/orders/{order_id}").json() == detail_after
                        assert not errors, errors
                        print(
                            "OK: W14 clean-env full journey budget 1500, compare combo adoption, "
                            "student policy Q&A preserving canvas, save/resume, return change, "
                            "booking 4 tickets, single refund leaves other 3 tickets unchanged"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
