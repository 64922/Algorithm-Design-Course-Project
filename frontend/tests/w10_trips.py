from __future__ import annotations

import sys
import tempfile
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
FUTURE = TODAY + timedelta(days=3)
RETURN = TODAY + timedelta(days=4)
FUTURE2 = TODAY + timedelta(days=5)
FUTURE3 = TODAY + timedelta(days=6)
FUTURE4 = TODAY + timedelta(days=7)
PAST = TODAY - timedelta(days=8)


def _seed(database_url: str) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        with database.session() as session:
            seed_simulated_railway(
                session,
                start_date=TODAY - timedelta(days=10),
                end_date=TODAY + timedelta(days=8),
            )
    finally:
        database.dispose()


def yuan(fen: int | None) -> str:
    if fen is None:
        return "待核实"
    return f"¥{fen // 100}" if fen % 100 == 0 else f"¥{fen / 100:.2f}"


def minutes_text(minutes: int | None) -> str:
    if minutes is None:
        return "待核实"
    if minutes >= 60:
        hours, rest = divmod(minutes, 60)
        return f"{hours}小时{rest}分" if rest else f"{hours}小时"
    return f"{minutes}分"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w10-trips-") as temp_dir:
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
                        page.set_default_timeout(15000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc) + " STACK " + str(getattr(exc, "stack", ""))))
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

                        def open_my_trips() -> None:
                            page.get_by_title("我的行程", exact=True).click()
                            expect(loc(".trPage")).to_be_visible()

                        def toast(text: str) -> None:
                            expect(loc("[role='status']").last).to_contain_text(text)

                        def plan_text(people: str, origin: str, dest: str, dep: date,
                                      ret: date | None = None, budget: int = 2000) -> str:
                            suffix = f"，{ret.isoformat()}返程" if ret else ""
                            trip = "往返" if ret else ""
                            return (
                                f"帮我规划{people}从{origin}到{dest}{trip}，"
                                f"{dep.isoformat()}出发{suffix}，总预算{budget}元"
                            )

                        def send_and_get_plan(text: str) -> tuple[str, str]:
                            send(text)
                            planner = loc("aside.planner[aria-label='行程画布']")
                            expect(planner).to_be_visible()
                            items = api.get("/api/conversations").json()["items"]
                            conv_id = items[0]["id"]
                            detail = api.get(f"/api/conversations/{conv_id}").json()
                            plan_id = detail["state"]["focus"]["active_plan"]["trip_id"]
                            return conv_id, plan_id

                        def save_current_plan() -> None:
                            loc(".prDock .prPrimary").click()
                            expect(loc(".prDock .prPrimary")).to_have_text("已保存")

                        # 1. 空态：开始规划建首份计划（真实保存 DRAFT→SAVED）。
                        open_my_trips()
                        expect(loc(".trEmpty h2")).to_have_text("下一站，想去哪里？")
                        expect(loc(".trEmpty .primary")).to_have_text("开始规划")
                        loc(".trEmpty .primary").click()
                        expect(composer).to_be_visible()
                        conv1, plan1 = send_and_get_plan(
                            plan_text("两个人", "武汉", "上海", FUTURE, RETURN)
                        )
                        expect(loc(".prDock .prPrimary")).to_have_text("保存计划")
                        save_current_plan()
                        toast("已保存到我的行程")
                        saved1 = api.get(f"/api/trips/{plan1}").json()
                        assert saved1["plan"]["status"] == "SAVED" and saved1["revision"] == 2
                        # 重复点击已保存不重复写入。
                        loc(".prDock .prPrimary").click()
                        toast("计划已保存")
                        assert api.get(f"/api/trips/{plan1}").json()["revision"] == 2
                        first_title = saved1["plan"]["title"]

                        # 2. 通过文字创建不同路线、日期和保存状态的计划。
                        loc("button.new").click()
                        conv2, plan2 = send_and_get_plan(
                            plan_text("一个人", "成都", "重庆", FUTURE2, budget=1200)
                        )
                        save_current_plan()
                        loc("button.new").click()
                        conv3, plan3 = send_and_get_plan(
                            plan_text("一个人", "北京", "上海", FUTURE4, budget=1500)
                        )
                        save_current_plan()
                        # 通过画布编辑改期到过去并重新保存，验证日期已过但无有效票的计划归入规划中分类。
                        label("编辑条件").click()
                        edit3 = page.get_by_role("dialog")
                        edit3.locator(".prDates input[type='date']").nth(0).fill(PAST.isoformat())
                        with page.expect_request(
                            lambda req: req.method == "PATCH" and f"/api/trips/{plan3}" in req.url
                        ):
                            page.get_by_text("应用修改", exact=True).click()
                        expect(edit3).to_have_count(0)
                        expect(loc(".prDock .prPrimary")).to_have_text("保存计划")
                        loc(".prDock .prPrimary").click()
                        save_dialog3 = page.get_by_role("dialog")
                        expect(save_dialog3).to_contain_text("保存行程")
                        save_dialog3.get_by_role("button", name="更新原计划").click()
                        toast("已保存行程")
                        expect(loc(".prDock .prPrimary")).to_have_text("已保存")
                        past_plan = api.get(f"/api/trips/{plan3}").json()
                        assert past_plan["plan"]["status"] == "SAVED"
                        assert past_plan["plan"]["segments"][0]["constraints"]["departure_date"] == PAST.isoformat()
                        loc("button.new").click()
                        conv4, plan4 = send_and_get_plan(
                            plan_text("一个人", "南京", "上海", FUTURE3, budget=900)
                        )
                        assert api.get(f"/api/trips/{plan4}").json()["plan"]["status"] == "DRAFT"

                        # 3. 我的行程列表、分类/搜索/排序、照片与横幅倒计时。
                        open_my_trips()
                        listing = api.get("/api/trips").json()
                        assert listing["today"] == TODAY.isoformat()
                        expect(loc(".trTop small")).to_have_text("模拟日期　" + TODAY.strftime("%Y.%m.%d"))
                        cards = loc(".trCard")
                        expect(cards).to_have_count(4)
                        expect(loc(".cityGrid .viewCity")).to_have_count(12)
                        expect(loc(".trPhoto img")).to_have_count(4)
                        assert loc(".trPhoto img").evaluate_all(
                            "imgs => imgs.length === 4 && imgs.every(i => i.complete && i.naturalWidth > 0)"
                        )
                        banner = loc(".trBanner")
                        expect(banner).to_be_visible()
                        expect(banner.locator("h2")).to_have_text(first_title)
                        expect(banner.locator(".trEyebrow")).to_contain_text("距出发还有 3 天")
                        expect(banner.locator(".trMeta")).to_contain_text("2 人")

                        filters = loc(".trFilters button")
                        expect(filters.nth(0)).to_contain_text("4")
                        expect(filters.nth(1)).to_contain_text("2")
                        expect(filters.nth(2)).to_contain_text("2")
                        expect(filters.nth(3)).to_contain_text("0")
                        filters.nth(1).click()
                        expect(cards).to_have_count(2)
                        expect(cards.filter(has_text="北京至上海单程")).to_contain_text("规划中")
                        expect(loc(".trBanner")).to_have_count(0)
                        filters.nth(2).click()
                        expect(cards).to_have_count(2)
                        expect(loc(".trBanner")).to_be_visible()
                        filters.nth(3).click()
                        expect(cards).to_have_count(0)
                        expect(loc(".trEmpty h2")).to_have_text("没有匹配的行程")
                        expect(loc(".trBanner")).to_have_count(0)
                        filters.nth(0).click()
                        expect(cards).to_have_count(4)

                        search = label("搜索行程")
                        search.fill("成都")
                        expect(cards).to_have_count(1)
                        expect(cards.first).to_contain_text("成都")
                        expect(loc(".trBanner")).to_have_count(0)
                        expect(loc(".cityGrid")).to_have_count(0)
                        search.fill("不存在")
                        expect(loc(".trEmpty h2")).to_have_text("没有匹配的行程")
                        loc(".trEmpty .primary").click()
                        expect(cards).to_have_count(4)
                        expect(loc(".cityGrid .viewCity")).to_have_count(12)

                        items_now = {item["title"]: item for item in api.get("/api/trips").json()["items"]}
                        label("行程排序").select_option("0")
                        expected_departure = [
                            item["title"] for item in sorted(
                                items_now.values(),
                                key=lambda row: row["departure_date"] or "",
                                reverse=True,
                            )
                        ]
                        expect(cards.locator("h4")).to_have_text(expected_departure)
                        label("行程排序").select_option("1")
                        expected_edited = [
                            item["title"] for item in sorted(
                                items_now.values(),
                                key=lambda row: row["updated_at"],
                                reverse=True,
                            )
                        ]
                        expect(cards.locator("h4")).to_have_text(expected_edited)
                        label("行程排序").select_option("0")

                        # 重命名管理保持持久化与版本更新（沿用 LibraryDialog 文案）。
                        plan4_card = cards.filter(has_text="南京")
                        plan4_card.get_by_role("button", name="管理").click()
                        expect(page.get_by_role("dialog")).to_contain_text("管理行程")
                        page.get_by_role("button", name="重命名", exact=True).click()
                        assert label("行程名称").get_attribute("maxlength") == "200"
                        label("行程名称").fill("金陵慢游")
                        page.get_by_role("button", name="保存名称").click()
                        toast("已重命名")
                        expect(cards.filter(has_text="金陵慢游")).to_have_count(1)
                        renamed = api.get(f"/api/trips/{plan4}").json()
                        assert renamed["plan"]["title"] == "金陵慢游"
                        assert renamed["plan"]["status"] == "DRAFT" and renamed["revision"] == 2

                        # 4. 详情：票面、时间线、经停、城市停留、乘车人与费用对照真实数据。
                        cards.filter(has_text=first_title).locator(".trOpen").click()
                        expect(loc(".trDetails")).to_be_visible()
                        detail1 = api.get(f"/api/trips/{plan1}").json()
                        canvas1 = detail1["canvas"]
                        expect(loc(".trBack")).to_have_text("返回行程列表")
                        expect(loc(".trDetails .prSegment")).to_have_count(2)
                        expect(loc(".trDetails .prStay")).to_contain_text("上海停留")
                        expect(loc(".trDetails aside")).to_contain_text("本人、小王")
                        expect(loc(".trDetails aside")).to_contain_text("全程合计")
                        expect(loc(".trDetails aside")).to_contain_text(yuan(canvas1["total_price_fen"]))
                        expect(loc(".trDetails aside")).to_contain_text("人均费用")
                        expect(loc(".trDetails aside")).to_contain_text("暂未关联模拟订单")
                        expect(loc(".trDetails")).to_contain_text(canvas1["segments"][0]["legs"][0]["train_number"])
                        leg1 = canvas1["segments"][0]["legs"][0]
                        stops_button = loc(".trDetails .prTimes button").first
                        if leg1["stops"] is None:
                            expect(stops_button).to_contain_text("经停信息不可用")
                            stops_button.click()
                            expect(loc(".trDetails .prStops").first).to_contain_text("经停信息不可用")
                        else:
                            middle = leg1["stops"][1:-1]
                            expect(stops_button).to_contain_text(f"经停 {len(middle)} 站")
                            stops_button.click()
                            expect(loc(".trDetails .prStops").first).to_contain_text(middle[0]["station_name"])
                        loc(".trBack").click()
                        expect(loc(".trDetails")).to_have_count(0)

                        # 5. 两至三份计划并列核对费用/耗时/日期/车次，不同路线不排名。
                        target_titles = [first_title, items_now["成都至重庆单程"]["title"]]
                        for title in target_titles:
                            cards.filter(has_text=title).get_by_role("button", name="对比").click()
                        expect(loc(".trSelection")).to_contain_text("已选 2 / 3 份计划")
                        loc(".trSelection .primary").click()
                        expect(loc(".trMetrics")).to_have_count(2)
                        expect(loc(".trWrap h3")).to_have_text("已保存计划对比 · 2 份")
                        assert "repeat(2" in (loc(".trGrid").get_attribute("style") or "")
                        for plan_id in (plan1, plan2):
                            compare_canvas = api.get(f"/api/trips/{plan_id}").json()["canvas"]
                            card = loc(".trCard").filter(
                                has_text=compare_canvas["segments"][0]["legs"][0]["train_number"]
                            )
                            expect(card.locator(".trInfo b")).to_contain_text(
                                yuan(compare_canvas["total_price_fen"])
                            )
                            expect(card.locator(".trMetrics")).to_contain_text(
                                "人均 " + yuan(compare_canvas["per_passenger_fen"])
                            )
                            expect(card.locator(".trMetrics")).to_contain_text(
                                minutes_text(compare_canvas["total_travel_minutes"])
                            )
                            expect(card.locator(".trMetrics")).to_contain_text(
                                compare_canvas["segments"][-1]["departure_date"][5:]
                            )
                            expect(card.locator(".trMetrics")).to_contain_text(
                                compare_canvas["segments"][-1]["destination"]["city"]
                            )
                        metrics_text = loc(".trMetrics").all_inner_texts()
                        assert not any(word in " ".join(metrics_text) for word in ("推荐", "最优", "排名", "更便宜", "更快"))
                        loc(".trBack").click()
                        expect(cards).to_have_count(4)
                        expect(loc(".trSelection")).to_contain_text("已选 2 / 3 份计划")
                        cards.filter(has_text="北京至上海单程").get_by_role("button", name="对比").click()
                        expect(loc(".trSelection")).to_contain_text("已选 3 / 3 份计划")
                        loc(".trSelection .primary").click()
                        expect(loc(".trMetrics")).to_have_count(3)
                        expect(loc(".trWrap h3")).to_have_text("已保存计划对比 · 3 份")
                        assert "repeat(3" in (loc(".trGrid").get_attribute("style") or "")
                        loc(".trBack").click()
                        expect(loc(".trSelection")).to_contain_text("已选 3 / 3 份计划")
                        loc(".trSelection button").filter(has_text="清空").click()
                        expect(loc(".trSelection")).to_have_count(0)

                        # 6. 明确选择计划续编：新建独立会话并绑定最新 revision。
                        conversations_before = len(api.get("/api/conversations").json()["items"])
                        cards.filter(has_text=first_title).get_by_role("button", name="继续规划").click()
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 2")
                        resend_list = api.get("/api/conversations").json()["items"]
                        assert len(resend_list) == conversations_before + 1
                        resumed_conv = resend_list[0]["id"]
                        resumed_detail = api.get(f"/api/conversations/{resumed_conv}").json()
                        assert resumed_detail["state"]["focus"]["active_plan"] == {
                            "trip_id": plan1, "revision": 2,
                        }
                        assert resumed_conv != conv1
                        assert api.get(f"/api/conversations/{conv1}").json()["state"]["focus"]["active_plan"]["revision"] == 2

                        # 7. 续编改期 + 增加乘车人：内容修改回到规划中（待保存）。
                        label("编辑条件").click()
                        dialog = page.get_by_role("dialog")
                        expect(dialog).to_be_visible()
                        dialog.locator(".prDates input[type='date']").nth(0).fill((TODAY + timedelta(days=5)).isoformat())
                        dialog.locator(".prDates input[type='date']").nth(1).fill((TODAY + timedelta(days=6)).isoformat())
                        page.get_by_text("小李", exact=True).click()
                        with page.expect_request(
                            lambda req: req.method == "PATCH" and f"/api/trips/{plan1}" in req.url
                        ):
                            page.get_by_text("应用修改", exact=True).click()
                        expect(dialog).to_have_count(0)
                        expect(planner).to_contain_text("版本 3")
                        expect(loc(".prDock .prPrimary")).to_have_text("保存计划")
                        modified1 = api.get(f"/api/trips/{plan1}").json()
                        assert modified1["revision"] == 3 and modified1["plan"]["status"] == "DRAFT"
                        assert len(modified1["plan"]["passengers"]) == 3
                        assert [seg["constraints"]["departure_date"] for seg in modified1["plan"]["segments"]] == [
                            (TODAY + timedelta(days=5)).isoformat(), (TODAY + timedelta(days=6)).isoformat(),
                        ]

                        # 8. 更新原计划遇 409：提示最新版本、加载最新后重试保存成功。
                        external = api.patch(
                            f"/api/trips/{plan1}",
                            json={"expected_revision": 3, "title": "武汉周末三人行"},
                        )
                        assert external.status_code == 200, external.text
                        assert external.json()["revision"] == 4
                        loc(".prDock .prPrimary").click()
                        save_dialog = page.get_by_role("dialog")
                        expect(save_dialog).to_contain_text("保存行程")
                        expect(save_dialog).to_contain_text("修改计划不会变更已办理的车票")
                        expect(save_dialog.get_by_role("button", name="另存为新计划")).to_be_visible()
                        save_dialog.get_by_role("button", name="更新原计划").click()
                        conflict = loc(".planner .prConflict[role='alert']")
                        expect(conflict).to_contain_text("最新版本 4")
                        expect(conflict).to_contain_text("原计划已保留")
                        assert api.get(f"/api/trips/{plan1}").json()["plan"]["status"] == "DRAFT"
                        conflict.get_by_role("button", name="加载最新版本").click()
                        expect(conflict).to_have_count(0)
                        expect(planner).to_contain_text("版本 4")
                        expect(planner).to_contain_text("武汉周末三人行")
                        loc(".prDock .prPrimary").click()
                        dialog = page.get_by_role("dialog")
                        dialog.get_by_role("button", name="更新原计划").click()
                        toast("已保存行程")
                        expect(dialog).to_have_count(0)
                        expect(loc(".prDock .prPrimary")).to_have_text("已保存")
                        saved_retry = api.get(f"/api/trips/{plan1}").json()
                        assert saved_retry["revision"] == 5 and saved_retry["plan"]["status"] == "SAVED"
                        loc(".prDock .prPrimary").click()
                        toast("计划已保存")
                        assert api.get(f"/api/trips/{plan1}").json()["revision"] == 5

                        # 9. 再次修改并另存为新计划：独立副本并切换当前会话绑定。
                        label("编辑条件").click()
                        dialog = page.get_by_role("dialog")
                        page.get_by_text("小李", exact=True).click()
                        with page.expect_request(
                            lambda req: req.method == "PATCH" and f"/api/trips/{plan1}" in req.url
                        ):
                            page.get_by_text("应用修改", exact=True).click()
                        expect(dialog).to_have_count(0)
                        expect(planner).to_contain_text("版本 6")
                        loc(".prDock .prPrimary").click()
                        dialog = page.get_by_role("dialog")
                        with page.expect_request(
                            lambda req: req.method == "POST" and f"/api/trips/{plan1}/copy" in req.url
                        ):
                            dialog.get_by_role("button", name="另存为新计划").click()
                        toast("已另存副本")
                        expect(dialog).to_have_count(0)
                        expect(planner).to_contain_text("武汉周末三人行 · 副本")
                        expect(planner).to_contain_text("版本 1")
                        copied_plans = api.get("/api/trips").json()["items"]
                        copy_item = next(
                            item for item in copied_plans
                            if item["title"] == "武汉周末三人行 · 副本"
                        )
                        assert copy_item["status"] == "DRAFT" and copy_item["revision"] == 1
                        assert copy_item["id"] != plan1
                        bound = api.get(f"/api/conversations/{resumed_conv}").json()["state"]["focus"]["active_plan"]
                        assert bound == {"trip_id": copy_item["id"], "revision": 1}
                        copy_detail = api.get(f"/api/trips/{copy_item['id']}").json()
                        assert copy_detail["plan"]["status"] == "DRAFT" and len(copy_detail["plan"]["passengers"]) == 2
                        original_plan = api.get(f"/api/trips/{plan1}").json()
                        assert original_plan["revision"] == 7 and original_plan["plan"]["status"] == "SAVED"
                        assert original_plan["plan"]["title"] == "武汉周末三人行" and len(original_plan["plan"]["passengers"]) == 3
                        assert [seg["constraints"]["departure_date"] for seg in original_plan["plan"]["segments"]] == [
                            (TODAY + timedelta(days=5)).isoformat(), (TODAY + timedelta(days=6)).isoformat()]

                        # 10. 管理行程复制与删除确认（不删除乘车人；复制不携订单/状态）。
                        open_my_trips()
                        expect(cards).to_have_count(5)
                        cards.filter(has_text="成都至重庆单程").get_by_role("button", name="管理").click()
                        dialog = page.get_by_role("dialog")
                        dialog.get_by_role("button", name="复制行程").click()
                        dialog.get_by_role("button", name="确认复制").click()
                        toast("已复制为独立计划")
                        expect(dialog).to_have_count(0)
                        expect(cards).to_have_count(6)
                        copy2 = next(
                            item for item in api.get("/api/trips").json()["items"]
                            if item["title"] == "成都至重庆单程 · 副本"
                        )
                        assert copy2["status"] == "DRAFT" and copy2["revision"] == 1
                        original2 = api.get(f"/api/trips/{plan2}").json()
                        assert original2["plan"]["status"] == "SAVED"

                        copy2_card = cards.filter(has_text="成都至重庆单程 · 副本")
                        copy2_card.get_by_role("button", name="管理").click()
                        dialog = page.get_by_role("dialog")
                        dialog.get_by_role("button", name="删除行程").click()
                        expect(dialog).to_contain_text("删除后无法恢复此计划。已办理的订单和乘车记录将保留。")
                        dialog.get_by_role("button", name="关闭").click()
                        expect(dialog).to_have_count(0)
                        expect(cards).to_have_count(6)
                        copy2_card.get_by_role("button", name="管理").click()
                        dialog = page.get_by_role("dialog")
                        dialog.get_by_role("button", name="删除行程").click()
                        dialog.get_by_role("button", name="确认删除").click()
                        toast("计划已删除")
                        expect(cards).to_have_count(5)
                        assert api.get(f"/api/trips/{copy2['id']}").status_code == 404
                        passengers = api.get("/api/passengers").json()["items"]
                        assert len(passengers) == 5
                        assert [p["display_name"] for p in passengers] == [
                            "本人", "小王", "小李", "小张", "小陈",
                        ]
                        # 删除已保存计划不删除其他计划与乘车人。
                        assert api.get(f"/api/trips/{plan2}").json()["plan"]["status"] == "SAVED"

                        # 11. 今天出发行程不显示负倒计时：横幅与卡片显示“今天出发”。
                        loc("button.new").click()
                        send_and_get_plan(plan_text("一个人", "成都", "重庆", TODAY, budget=1200))
                        save_current_plan(); open_my_trips()
                        today_banner = loc(".trBanner")
                        expect(today_banner.locator(".trEyebrow")).to_contain_text("今天出发")
                        assert "还有 -" not in today_banner.inner_text()
                        expect(loc(".trCard .trPhoto span").filter(has_text="今天出发")).to_have_count(1)
                        assert db_path.exists() and not errors, errors
                        print(
                            "OK: formal trips real backend, empty start, save DRAFT->SAVED, list/category/search/sort/"
                            "photos/banner countdown/hide, rename, detail tickets/stops/stay/fees, 2-3 compare "
                            "without ranking, resume bound conversation, multi-passenger reschedule, save dialog "
                            "update/save-as restores original, stale 409 latest/retry, repeated save, copy independent, "
                            "delete confirm keeps passengers, today-departure banner"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
