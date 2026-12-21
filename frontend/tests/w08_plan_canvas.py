from __future__ import annotations

import sys
import tempfile
import time
from datetime import date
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
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.railway.seed import seed_simulated_railway  # noqa: E402

PLAN_TEXT = (
    "帮我规划三个人从武汉到上海往返，2027-01-08出发，2027-01-09返程，总预算2000元"
)


def _seed(database_url: str) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=date(2027, 1, 8),
                end_date=date(2027, 1, 10),
            )
    finally:
        database.dispose()


def yuan(fen: int) -> str:
    return f"¥{fen // 100}" if fen % 100 == 0 else f"¥{fen / 100:.2f}"


def _conversation_state(api: httpx.Client) -> tuple[str, dict]:
    items = api.get("/api/conversations").json()["items"]
    assert items, items
    conversation_id = items[0]["id"]
    detail = api.get(f"/api/conversations/{conversation_id}")
    assert detail.status_code == 200, detail.text
    return conversation_id, detail.json()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w08-canvas-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, _model_state):
            with _running_service(tmp_path, mock_base_url, seed=_seed) as (base, db_path, _log):
                with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900},
                            reduced_motion="reduce",
                        )
                        page.set_default_timeout(12000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc)))
                        loc = page.locator
                        label = page.get_by_label
                        page.goto(f"{base}/", wait_until="networkidle")
                        composer = loc("textarea[aria-label='出行需求']")

                        def send(text: str) -> None:
                            before = loc(".thread .question").count()
                            composer.fill(text)
                            label("发送消息").click()
                            expect(loc(".thread .question")).to_have_count(before + 1)
                            expect(label("发送消息")).to_be_visible()

                        # 1. 文字生成计划：真实 plan_trip 通过 SSE canvas.updated 驱动正式画布。
                        send(PLAN_TEXT)
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        conversation_id, detail = _conversation_state(api)
                        focus = detail["state"]["focus"]
                        plan_id = focus["active_plan"]["trip_id"]
                        assert focus["active_plan"]["revision"] == 1
                        trip = api.get(f"/api/trips/{plan_id}").json()
                        canvas = trip["canvas"]
                        total_fen = canvas["total_price_fen"]
                        diff_fen = canvas["budget_difference_fen"]
                        assert total_fen == 222600 and diff_fen == -22600, canvas
                        expect(loc(".prDock b")).to_have_text(yuan(total_fen))
                        expect(loc(".prAlert")).to_contain_text(f"超出 {yuan(-diff_fen)}")
                        expect(loc(".prReasons")).to_contain_text("本地模拟")
                        expect(loc(".prReasons")).to_contain_text("查询时间")
                        expect(loc(".prReasons")).to_contain_text("已查范围")
                        expect(planner).to_contain_text("版本 1")
                        first_leg = canvas["segments"][0]["legs"][0]
                        expect(loc(".stubRail").first).to_contain_text(first_leg["train_number"])
                        expect(loc(".stubRail").first).to_contain_text(first_leg["seat_type_name"])
                        expect(loc(".stubRail").first).to_contain_text(yuan(first_leg["price_fen"]))
                        expect(loc(".stubRail").first).to_contain_text("余票")
                        assert first_leg["stops"] is None
                        expect(loc(".stubRail").first).to_contain_text("经停信息不可用")
                        loc(".stubRail").first.get_by_role("button").click()
                        expect(loc(".prStops").first).to_contain_text("经停信息不可用")

                        # 保存计划接入真实持久化：DRAFT→SAVED、revision+1 且按钮更新。
                        loc(".prDock .prPrimary").click()
                        expect(loc("[role='status']")).to_contain_text("已保存到我的行程")
                        expect(loc(".prDock .prPrimary")).to_have_text("已保存")
                        saved_after_save = api.get(f"/api/trips/{plan_id}").json()
                        assert saved_after_save["plan"]["status"] == "SAVED"
                        assert saved_after_save["revision"] == 2
                        expect(planner).to_contain_text("版本 2")

                        # 2. 画布编辑：本地暂估 + 放弃不调后端 + 应用 PATCH 带 revision。
                        patch_requests: list[dict] = []
                        page.on(
                            "request",
                            lambda req: patch_requests.append(req.post_data_json)
                            if req.method == "PATCH" and "/api/trips/" in req.url
                            else None,
                        )
                        label("编辑条件").click()
                        dialog = page.get_by_role("dialog")
                        expect(dialog).to_be_visible()
                        expect(loc(".prEstimate")).to_contain_text("暂估")
                        label("预算（元）").fill("2300")
                        expect(loc(".prEstimate")).to_contain_text("暂估")
                        page.get_by_text("放弃修改", exact=True).click()
                        expect(dialog).to_have_count(0)
                        time.sleep(0.2)
                        assert patch_requests == []

                        label("编辑条件").click()
                        dialog = page.get_by_role("dialog")
                        page.get_by_text("小李", exact=True).click()
                        label("预算（元）").fill("2100")
                        expect(loc(".prEstimate")).to_contain_text("暂估")
                        with page.expect_request(
                            lambda req: req.method == "PATCH" and "/api/trips/" in req.url
                        ) as request_info:
                            page.get_by_text("应用修改", exact=True).click()
                        body = request_info.value.post_data_json
                        assert body["expected_revision"] == 2, body
                        assert body["changes"]["passenger_count"] == 2, body
                        assert body["changes"]["budget"] == {
                            "amount_fen": 210000,
                            "scope": "TRIP_TOTAL",
                        }, body
                        expect(dialog).to_have_count(0)
                        expect(loc(".prDock b")).to_have_text("¥1484")
                        expect(loc(".prCosts .prBudget")).to_contain_text("剩余 ¥616")
                        expect(planner).to_contain_text("版本 3")
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 3

                        # 3. 409 冲突保留原计划与草稿，加载最新版本后刷新标识。
                        external = api.patch(
                            f"/api/trips/{plan_id}",
                            json={"expected_revision": 3, "changes": {"passenger_count": 3}},
                        )
                        assert external.status_code == 200, external.text
                        assert external.json()["revision"] == 4
                        label("编辑条件").click()
                        dialog = page.get_by_role("dialog")
                        label("预算（元）").fill("2500")
                        page.get_by_text("应用修改", exact=True).click()
                        conflict = loc(".prConflict[role='alert']")
                        expect(conflict).to_contain_text("最新版本 4")
                        expect(conflict).to_contain_text("原计划已保留")
                        expect(loc(".prDock b")).to_have_text("¥1484")
                        expect(planner).to_contain_text("版本 3")
                        conflict.get_by_role("button", name="加载最新版本").click()
                        expect(conflict).to_have_count(0)
                        expect(loc(".prDock b")).to_have_text(yuan(total_fen))
                        expect(planner).to_contain_text("版本 4")
                        expect(dialog).to_contain_text("3 / 5")
                        page.get_by_text("放弃修改", exact=True).click()
                        expect(dialog).to_have_count(0)
                        expect(loc(".prCosts .prBudget")).to_contain_text("超出 ¥126")
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 4

                        # 4. 文字修改共用同一用例：SSE 更新画布且历史消息不变。
                        messages_before = api.get(
                            f"/api/conversations/{conversation_id}/messages"
                        ).json()["items"]
                        send("改成两个人")
                        expect(loc(".prDock b")).to_have_text("¥1484")
                        expect(planner).to_contain_text("版本 5")
                        expect(loc(".prAlert")).to_have_count(0)
                        messages_after = api.get(
                            f"/api/conversations/{conversation_id}/messages"
                        ).json()["items"]
                        assert messages_after[: len(messages_before)] == messages_before
                        assert len(messages_after) == len(messages_before) + 2
                        saved_state = _conversation_state(api)[1]["state"]
                        assert saved_state["focus"]["active_plan"] == {
                            "trip_id": plan_id,
                            "revision": 5,
                        }
                        assert saved_state["focus"]["last_canvas"]["total_price_fen"] == 148400
                        triprefs = [
                            ref
                            for ref in saved_state["result_refs"]
                            if ref.get("kind") == "trip" and ref.get("id") == plan_id
                        ]
                        assert triprefs[-1]["revision"] == 5
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 5

                        # 5. 刷新/重连带版本快照恢复，并从会话 last_canvas/GET 恢复最新版本。
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").first
                        expect(sidebar).to_be_visible()
                        sidebar.click()
                        expect(loc(".thread .question")).to_have_count(2)
                        expect(planner).to_be_visible()
                        expect(loc(".prDock b")).to_have_text("¥1484")
                        expect(planner).to_contain_text("版本 5")
                        expect(loc(".prCosts .prBudget")).to_contain_text("剩余 ¥616")
                        assert not errors, errors

                        insert_tables = httpx.get(
                            f"{base}/api/health", timeout=5.0, trust_env=False
                        )
                        assert insert_tables.status_code == 200
                        print(
                            "OK: formal plan canvas real plan_trip/modify_trip SSE, source/stops/remaining, "
                            "editor PATCH revision/409 latest, abandon, refresh recovery"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
