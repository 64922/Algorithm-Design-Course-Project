from __future__ import annotations

import json
import re
import sys
import tempfile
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
    "帮我规划两个人从武汉到上海往返，2027-01-08出发，2027-01-09返程，总预算2000元"
)


def _seed(database_url: str) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        with database.session() as session:
            seed_simulated_railway(
                session, start_date=date(2027, 1, 8), end_date=date(2027, 1, 10)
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


def _messages(api: httpx.Client, conversation_id: str) -> list[dict]:
    response = api.get(f"/api/conversations/{conversation_id}/messages")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _leg_train(leg: dict) -> str:
    if "train_number" in leg:
        return str(leg["train_number"])
    return str(leg["service_snapshot"]["train_number"])


def _section_trains(segments: list[dict]) -> list[list[str]]:
    return [
        [_leg_train(leg) for leg in sorted(segment["legs"], key=lambda i: i["position"])]
        for segment in sorted(segments, key=lambda item: item["position"])
    ]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w09-compare-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, _model_state):
            with _running_service(tmp_path, mock_base_url, seed=_seed) as (base, _db_path, _log):
                with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900},
                            reduced_motion="reduce",
                        )
                        page.set_default_timeout(12000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc) + " STACK " + str(getattr(exc, "stack", ""))))
                        loc = page.locator
                        label = page.get_by_label
                        page.goto(f"{base}/", wait_until="networkidle")
                        composer = loc("textarea[aria-label='出行需求']")

                        def send(text: str, expect_question: bool = True) -> None:
                            before = loc(".thread .question").count()
                            composer.fill(text)
                            label("发送消息").click()
                            if expect_question:
                                expect(loc(".thread .question")).to_have_count(before + 1)
                            expect(label("发送消息")).to_be_visible()

                        # 1. 规划 → 正式对比入口
                        send(PLAN_TEXT)
                        planner = loc("aside.planner[aria-label='行程画布']")
                        expect(planner).to_be_visible()
                        conversation_id, detail1 = _conversation_state(api)
                        state1 = detail1["state"]
                        plan_id = state1["focus"]["active_plan"]["trip_id"]
                        assert state1["focus"]["active_plan"]["revision"] == 1
                        canvas1 = state1["focus"]["last_canvas"]
                        comparison1 = canvas1["comparison"]
                        assert comparison1["plan_id"] == plan_id
                        assert comparison1["revision"] == 1
                        assert len(comparison1["options"]) == 3
                        assert comparison1["adoptable"] is True
                        options = comparison1["options"]
                        option_trains = [
                            _section_trains(option["segments"]) for option in options
                        ]
                        first_set_id = canvas1["result_set_id"]
                        assert first_set_id in state1["focus"]["planning_result_sets"]

                        loc(".prDock button[title='对比方案']").click()
                        cp = loc("aside.cp.cpC")
                        expect(cp).to_be_visible()
                        expect(loc(".cp .grip")).to_have_attribute("aria-valuenow", "64")
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(3)
                        expect(cp).to_contain_text(yuan(options[0]["total_price_fen"]))
                        expect(cp).to_contain_text(yuan(options[1]["total_price_fen"]))
                        expect(cp).to_contain_text(yuan(options[2]["total_price_fen"]))
                        expect(cp.locator(".cpBar").first).to_be_visible()
                        expect(cp.locator(".cpLeg").first).to_be_visible()
                        expect(cp.locator(".cpLeg svg[role='img']").first).to_be_visible()
                        expect(cp.locator(".cpTime sup").first).to_be_visible()
                        expect(cp).to_contain_text("预算剩余")
                        expect(cp).to_contain_text("已用")
                        expect(cp.locator(".cpWarn[role='alert']")).to_have_count(0)
                        assert loc(".cpWarn").count() == 0

                        # 1.1 受控路由：两套候选布局 + 未知库存单项禁用（真实候选数据裁剪）
                        two_once = {"armed": True}

                        def intercept_two_options(route):
                            response = route.fetch()
                            if two_once["armed"]:
                                payload = response.json()
                                canvas = payload["state"]["focus"]["last_canvas"]
                                comparison = canvas["comparison"]
                                comparison["options"] = comparison["options"][:2]
                                comparison["pareto_option_ids"] = comparison["pareto_option_ids"][:2]
                                comparison["options"][1]["adoptable"] = False
                                comparison["options"][1]["unavailable_reason"] = (
                                    "存在待核实项：余票状态未知，待核实，暂不可采用。"
                                )
                                comparison["adoptable"] = True
                                route.fulfill(
                                    status=response.status,
                                    content_type="application/json",
                                    body=json.dumps(payload, ensure_ascii=False),
                                )
                                two_once["armed"] = False
                            else:
                                route.continue_()

                        page.route(
                            f"**/api/conversations/{conversation_id}", intercept_two_options
                        )
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").first
                        expect(sidebar).to_be_visible()
                        sidebar.click()
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 1")
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(2)
                        first_cols_style = cp.locator(".cpCols").first.get_attribute("style") or ""
                        assert "repeat(2" in first_cols_style, first_cols_style
                        expect(cp.locator(".cpUse").first).to_be_enabled()
                        expect(cp.locator(".cpUse").nth(1)).to_be_disabled()
                        expect(cp).to_contain_text("待核实")
                        send("采用第二套方案", expect_question=False)
                        expect(loc("[role='status']")).to_contain_text("待核实")
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 1
                        page.unroute(
                            f"**/api/conversations/{conversation_id}", intercept_two_options
                        )
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").first
                        expect(sidebar).to_be_visible()
                        sidebar.click()
                        expect(planner).to_be_visible()
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(3)

                        # 2. 展开/恢复/草稿保留 + 键盘调整宽度
                        composer.fill("保留的草稿")
                        cp.locator("button[title='展开对比']").click()
                        expect(loc(".work")).to_have_class(re.compile(r"cpFull"))
                        expect(loc(".chat")).to_be_hidden()
                        cp.locator("button[title='恢复分栏']").click()
                        expect(loc(".chat")).to_be_visible()
                        expect(composer).to_have_value("保留的草稿")
                        expect(loc(".cp .grip")).to_have_attribute("aria-valuenow", "64")
                        loc(".cp .grip").press("ArrowLeft")
                        expect(loc(".cp .grip")).to_have_attribute("aria-valuenow", "66")
                        loc(".cp .grip").press("ArrowRight")
                        expect(loc(".cp .grip")).to_have_attribute("aria-valuenow", "64")
                        composer.fill("")

                        # 3. 评分展开（五维）
                        cp.get_by_role("button", name="为什么推荐").click()
                        expect(cp.locator(".cpWhy")).to_be_visible()
                        expect(cp.locator(".cpScore").first).to_contain_text("综合得分")
                        expect(cp.locator(".cpScore").first.locator(".cpDim")).to_have_count(5)
                        expect(cp.locator(".cpScore").first).to_contain_text("总价")
                        expect(cp.locator(".cpScore").first).to_contain_text("换乘便利")
                        expect(cp.locator(".cpScore").first).to_contain_text("车型与席别")

                        # 4. 正式对比模式下文字比较/推荐仍走后端标准路径
                        messages_before = len(_messages(api, conversation_id))
                        send("比较一下方案")
                        expect(cp).to_be_visible()
                        assert len(_messages(api, conversation_id)) == messages_before + 2
                        send("推荐经济方案")
                        expect(cp).to_be_visible()
                        assert len(_messages(api, conversation_id)) == messages_before + 4
                        messages_before_intercept = len(_messages(api, conversation_id))

                        # 5. 文字组合 + 锁定 + 模糊时间澄清
                        send("第一套去程和第二套返程组合", expect_question=False)
                        expect(cp.locator(".cpDock")).to_be_visible()
                        combo_total = 0
                        for position, option in ((0, options[0]), (1, options[1])):
                            segment = next(
                                item for item in option["segments"]
                                if item["position"] == position + 1
                            )
                            combo_total += sum(leg["price_fen"] for leg in segment["legs"]) * 2
                        expect(cp.locator(".cpDock")).to_contain_text(yuan(combo_total))
                        expect(composer).to_have_value("")
                        expect(loc("[role='status']")).to_contain_text("已组合")

                        outbound_cell0 = cp.locator("section").nth(0).locator(".cpCell").nth(0)
                        outbound_cell0.locator(".cpLeg button[title='锁定此段']").click()
                        expect(outbound_cell0.locator(".cpLeg button[title='解锁此段']")).to_be_visible()
                        other_outbound = cp.locator("section").nth(0).locator(".cpCell").nth(1)
                        expect(other_outbound.locator(".cpPick button").first).to_be_disabled()
                        outbound_cell0.locator(".cpLeg button[title='解锁此段']").click()
                        expect(other_outbound.locator(".cpPick button").first).to_be_enabled()

                        send("选最便宜的那个，但是返程不要太晚", expect_question=False)
                        expect(loc("[role='status']")).to_contain_text("请给出具体到站或出发时刻")
                        expect(cp.locator(".cpDock")).to_be_visible()
                        assert len(_messages(api, conversation_id)) == messages_before_intercept

                        # 6. 采用组合（PATCH selection segment_option_ids）
                        with page.expect_request(
                            lambda req: req.method == "PATCH" and "/api/trips/" in req.url
                        ) as request_info:
                            cp.locator(".cpDock button.primary").click()
                        body = request_info.value.post_data_json
                        assert body["expected_revision"] == 1, body
                        assert body["changes"]["selection"]["result_set_id"] == first_set_id
                        assert body["changes"]["selection"]["segment_option_ids"] == [
                            options[0]["option_id"],
                            options[1]["option_id"],
                        ], body
                        expect(planner).to_be_visible()
                        expect(cp).to_have_count(0)
                        expect(loc(".prDock b")).to_have_text(yuan(combo_total))
                        expect(planner).to_contain_text("版本 2")
                        expect(loc("[role='status']")).to_contain_text("已采用方案，行程已更新")
                        state2 = _conversation_state(api)[1]["state"]
                        assert state2["focus"]["active_plan"] == {
                            "trip_id": plan_id,
                            "revision": 2,
                        }
                        assert state2["focus"]["last_canvas"]["comparison"]["revision"] == 2
                        assert state2["focus"]["last_canvas"]["comparison"]["adoptable"] is True
                        assert len(state2["focus"]["planning_result_sets"]) == 2
                        assert state2["focus"]["last_canvas"]["result_set_id"] != first_set_id
                        saved2 = api.get(f"/api/trips/{plan_id}").json()
                        combo_trains = _section_trains(saved2["plan"]["segments"])
                        assert combo_trains[0] == option_trains[0][0]
                        assert combo_trains[1] == option_trains[1][1]

                        # 7. 再次打开对比：文字采用单套方案（PATCH selection option_id）
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(3)
                        send("采用第二套方案", expect_question=False)
                        expect(planner).to_be_visible()
                        expect(loc(".prDock b")).to_have_text(yuan(options[1]["total_price_fen"]))
                        expect(planner).to_contain_text("版本 3")
                        expect(loc("[role='status']")).to_contain_text("已采用方案，行程已更新")
                        state3 = _conversation_state(api)[1]["state"]
                        assert state3["focus"]["active_plan"]["revision"] == 3
                        assert state3["focus"]["last_canvas"]["comparison"]["revision"] == 3
                        assert len(state3["focus"]["planning_result_sets"]) == 3
                        saved3 = api.get(f"/api/trips/{plan_id}").json()
                        assert _section_trains(saved3["plan"]["segments"]) == option_trains[1]

                        # 8. 采用后后续对话一致：文字预算修改沿用新 revision
                        send("把预算改成1800元")
                        expect(planner).to_contain_text("版本 4")
                        expect(loc(".prDock b")).to_have_text(yuan(options[1]["total_price_fen"]))
                        state4 = _conversation_state(api)[1]["state"]
                        assert state4["focus"]["active_plan"]["revision"] == 4
                        assert state4["focus"]["last_canvas"]["revision"] == 4
                        assert state4["focus"]["last_canvas"]["comparison"]["revision"] == 4
                        saved4 = api.get(f"/api/trips/{plan_id}").json()
                        assert saved4["revision"] == 4
                        assert _section_trains(saved4["plan"]["segments"]) == option_trains[1]
                        assert saved4["plan"]["hard_budget"]["amount_fen"] == 180000

                        # 9. 旧引用/查询失败禁用与重试恢复：通过受控路由模拟旧失败画布
                        # 外部修改预算使结果不可采用（真实后端校验），再由受控路由标记为查询失败。
                        over = api.patch(
                            f"/api/trips/{plan_id}",
                            json={
                                "expected_revision": 4,
                                "changes": {
                                    "budget": {"amount_fen": 90000, "scope": "TRIP_TOTAL"}
                                },
                            },
                        )
                        assert over.status_code == 200, over.text
                        assert over.json()["revision"] == 5
                        assert over.json()["canvas"]["comparison"]["adoptable"] is False
                        assert "¥" in over.json()["canvas"]["comparison"]["unavailable_reason"]

                        fail_once = {"armed": True}

                        def intercept_conversation(route):
                            response = route.fetch()
                            if fail_once["armed"]:
                                payload = response.json()
                                canvas = payload["state"]["focus"]["last_canvas"]
                                comparison = canvas["comparison"]
                                comparison["adoptable"] = False
                                comparison["unavailable_reason"] = (
                                    "查询失败或数据不可用，已保留上次结果供参考，禁止采用旧数据；"
                                    "请重试成功后再采用。"
                                )
                                failure_gap = {
                                    "code": "DATA_UNAVAILABLE",
                                    "severity": "UNVERIFIED",
                                    "message": "在线查询失败：数据不可用，待核实",
                                }
                                canvas["coverage_gaps"] = [failure_gap]
                                route.fulfill(
                                    status=response.status,
                                    content_type="application/json",
                                    body=json.dumps(payload, ensure_ascii=False),
                                )
                                fail_once["armed"] = False
                            else:
                                route.continue_()

                        page.route(
                            f"**/api/conversations/{conversation_id}", intercept_conversation
                        )
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").first
                        expect(sidebar).to_be_visible()
                        sidebar.click()
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 5")
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpWarn")).to_contain_text("查询失败")
                        expect(cp.locator(".cpWarn")).to_contain_text("禁止采用旧数据")
                        expect(cp.locator(".cpUse").first).to_be_disabled()
                        # 查询失败/不可用时禁止采用，文本选择提示原因且不修改计划
                        send("采用第一套方案", expect_question=False)
                        expect(loc("[role='status']")).to_contain_text("查询失败")
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 5

                        # 外部恢复预算生成新 revision，重试（刷新服务器画布）成功恢复
                        restored = api.patch(
                            f"/api/trips/{plan_id}",
                            json={
                                "expected_revision": 5,
                                "changes": {
                                    "budget": {"amount_fen": 200000, "scope": "TRIP_TOTAL"}
                                },
                            },
                        )
                        assert restored.status_code == 200, restored.text
                        assert restored.json()["revision"] == 6
                        assert restored.json()["canvas"]["comparison"]["adoptable"] is True
                        cp.locator(".cpWarn button").first.click()
                        expect(cp.locator(".cpWarn")).to_have_count(0)
                        expect(cp.locator(".cpUse").first).to_be_enabled()
                        assert _conversation_state(api)[1]["state"]["focus"]["active_plan"]["revision"] == 6
                        # 恢复后可以正常采用
                        send("采用第一套方案", expect_question=False)
                        expect(planner).to_contain_text("版本 7")
                        assert _conversation_state(api)[1]["state"]["focus"]["active_plan"]["revision"] == 7
                        page.unroute(f"**/api/conversations/{conversation_id}")

                        # 10. 一套布局 + 旧引用（结果集与当前画布不一致）拒绝
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpCols").first.locator("article")).to_have_count(1)
                        one_style = cp.locator(".cpCols").first.get_attribute("style") or ""
                        assert "repeat(1" in one_style, one_style
                        cp.locator("button[title='返回行程']").click()
                        expect(planner).to_be_visible()

                        old_once = {"armed": True}

                        def intercept_old_reference(route):
                            response = route.fetch()
                            if old_once["armed"]:
                                payload = response.json()
                                canvas = payload["state"]["focus"]["last_canvas"]
                                canvas["comparison"]["result_set_id"] = (
                                    "00000000-0000-0000-0000-000000000000"
                                )
                                route.fulfill(
                                    status=response.status,
                                    content_type="application/json",
                                    body=json.dumps(payload, ensure_ascii=False),
                                )
                                old_once["armed"] = False
                            else:
                                route.continue_()

                        page.route(
                            f"**/api/conversations/{conversation_id}", intercept_old_reference
                        )
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").first
                        expect(sidebar).to_be_visible()
                        sidebar.click()
                        expect(planner).to_be_visible()
                        expect(planner).to_contain_text("版本 7")
                        loc(".prDock button[title='对比方案']").click()
                        expect(cp).to_be_visible()
                        expect(cp.locator(".cpWarn")).to_contain_text("不一致")
                        expect(cp.locator(".cpUse").first).to_be_disabled()
                        send("采用第一套方案", expect_question=False)
                        expect(loc("[role='status']")).to_contain_text("不一致")
                        assert api.get(f"/api/trips/{plan_id}").json()["revision"] == 7
                        assert not errors, errors
                        print(
                            "OK: formal compare real backend, 64% width, expand/restore draft, score, "
                            "text compare/recommend, combo/lock/fuzzy clarify, PATCH adopt single/combo, "
                            "follow-up modify, 1/2 option layouts, unknown-stock disabled, old reference "
                            "reject, failure disabled + retry recovery"
                        )
                        browser.close()


if __name__ == "__main__":
    main()
