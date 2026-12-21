from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright
from streaming_mock import TEST_KEY, _mock_openai, _running_service


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-branch-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, state):
            with _running_service(tmp_path, mock_base_url) as (base, _db, log_path):
                with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        context = browser.new_context(
                            viewport={"width": 1440, "height": 900},
                            reduced_motion="reduce",
                        )
                        context.grant_permissions(["clipboard-read", "clipboard-write"])
                        page = context.new_page()
                        page.set_default_timeout(8000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc)))
                        loc = page.locator
                        composer = loc("textarea[aria-label='出行需求']")
                        page.goto(f"{base}/", wait_until="networkidle")

                        def conversations() -> list[dict[str, Any]]:
                            response = api.get("/api/conversations")
                            assert response.status_code == 200
                            return list(response.json()["items"])

                        def conversation_id() -> str:
                            return str(conversations()[0]["id"])

                        def messages(cid: str) -> list[dict[str, Any]]:
                            response = api.get(f"/api/conversations/{cid}/messages")
                            assert response.status_code == 200
                            return list(response.json()["items"])

                        def branches(cid: str) -> list[dict[str, Any]]:
                            response = api.get(f"/api/conversations/{cid}/branches")
                            assert response.status_code == 200
                            return list(response.json()["items"])

                        def questions() -> int:
                            return loc(".thread .question").count()

                        def send_and_wait(text: str, reply: str) -> None:
                            before = questions()
                            composer.fill(text)
                            page.get_by_label("发送消息").click()
                            expect(loc(".thread .question")).to_have_count(before + 1)
                            expect(page.get_by_label("发送消息")).to_be_visible()
                            expect(loc(".thread .reply").last).to_contain_text(reply)

                        def new_conversation() -> None:
                            page.get_by_title("新建对话").click()

                        # 1. 编辑第一问：旧版本连同后续追问归档，新版本只保留新问题。
                        send_and_wait("分支第一问", "分支第一版回答")
                        send_and_wait("分支追问", "追问回答")
                        cid = conversation_id()
                        before_view = branches(cid)
                        assert len(before_view) == 2
                        first_turn_id = before_view[0]["turn_id"]
                        assert first_turn_id == before_view[0]["user_message_id"]

                        loc(".question").first.hover()
                        page.get_by_title("编辑提问").first.click()
                        page.get_by_label("编辑提问", exact=True).fill("分支修改后")
                        page.get_by_text("保存并发送", exact=True).click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("修改后的回答")
                        expect(loc(".thread .question")).to_have_count(1)
                        expect(loc(".versions").first).to_contain_text("2 / 2")
                        edited_view = branches(cid)
                        assert len(edited_view) == 1
                        assert edited_view[0]["question"] == "分支修改后"
                        assert edited_view[0]["answer"] == "修改后的回答"
                        assert edited_view[0]["version_position"] == 1
                        assert edited_view[0]["version_count"] == 2
                        assert edited_view[0]["canvas"] is not None

                        # 2. 新版本继续追问且各版保存画布快照；切回旧版只恢复视图。
                        send_and_wait("分支新追问", "新分支追问回答")
                        expect(loc(".thread .question")).to_have_count(2)
                        assert branches(cid)[0]["version_position"] == 1
                        assert branches(cid)[0]["canvas"] is not None
                        assert branches(cid)[1]["canvas"] is not None
                        model_calls_before = len(state.requests)
                        messages_before = messages(cid)
                        page.get_by_title("上一版本").first.click()
                        expect(loc(".versions").first).to_contain_text("1 / 2")
                        expect(loc(".thread .question")).to_have_count(2)
                        expect(loc(".thread .question").first).to_have_text("分支第一问")
                        expect(loc(".thread .question").last).to_have_text("分支追问")
                        expect(loc(".thread .reply").first).to_contain_text("分支第一版回答")
                        expect(loc(".thread .reply").last).to_contain_text("追问回答")
                        assert messages(cid) == messages_before
                        assert len(state.requests) == model_calls_before
                        old_view = branches(cid)
                        assert [item["question"] for item in old_view] == ["分支第一问", "分支追问"]
                        assert old_view[0]["version_position"] == 0
                        assert old_view[0]["canvas"] is not None

                        # 3. 反馈归属具体版本：旧版本 UP，新版本 DOWN，切换与刷新后保持。
                        old_assistant = old_view[0]["assistant_message_id"]
                        page.get_by_title("有帮助", exact=True).first.click()
                        expect(page.get_by_title("有帮助", exact=True).first).to_have_attribute(
                            "aria-pressed", "true"
                        )
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            if branches(cid)[0]["feedback"] == "UP":
                                break
                            time.sleep(0.05)
                        assert branches(cid)[0]["feedback"] == "UP"
                        assert next(
                            item for item in messages(cid) if item["id"] == old_assistant
                        )["feedback"] == "UP"

                        page.get_by_title("下一版本").first.click()
                        expect(loc(".versions").first).to_contain_text("2 / 2")
                        expect(loc(".thread .question")).to_have_count(2)
                        expect(loc(".thread .question").first).to_have_text("分支修改后")
                        expect(loc(".thread .question").last).to_have_text("分支新追问")
                        expect(page.get_by_title("有帮助", exact=True).first).to_have_attribute(
                            "aria-pressed", "false"
                        )
                        page.get_by_title("不满意", exact=True).first.click()
                        expect(page.get_by_title("不满意", exact=True).first).to_have_attribute(
                            "aria-pressed", "true"
                        )
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            if branches(cid)[0]["feedback"] == "DOWN":
                                break
                            time.sleep(0.05)
                        new_view = branches(cid)
                        assert new_view[0]["feedback"] == "DOWN"
                        new_assistant = new_view[0]["assistant_message_id"]
                        assert new_assistant != old_assistant

                        # 4. 复制当前版本的正文。
                        page.get_by_title("上一版本").first.click()
                        expect(loc(".versions").first).to_contain_text("1 / 2")
                        page.get_by_title("复制回答").first.click()
                        expect(loc(".app > div[role='status']")).to_contain_text("已复制")
                        copied = page.evaluate("async () => navigator.clipboard.readText()")
                        assert copied == "分支第一版回答"

                        # 5. 刷新并重新打开会话：恢复版本位置、后续追问与反馈。
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").filter(
                            has_text="分支第一问"
                        )
                        expect(sidebar).to_have_count(1)
                        sidebar.click()
                        expect(loc(".thread .question")).to_have_count(2)
                        expect(loc(".versions").first).to_contain_text("1 / 2")
                        expect(page.get_by_title("有帮助", exact=True).first).to_have_attribute(
                            "aria-pressed", "true"
                        )
                        page.get_by_title("下一版本").first.click()
                        expect(loc(".thread .question")).to_have_count(2)
                        expect(loc(".thread .question").first).to_have_text("分支修改后")
                        expect(loc(".thread .question").last).to_have_text("分支新追问")
                        expect(page.get_by_title("不满意", exact=True).first).to_have_attribute(
                            "aria-pressed", "true"
                        )
                        assert new_assistant == branches(cid)[0]["assistant_message_id"]

                        # 6. 重新生成产生独立版本，可来回切换。
                        new_conversation()
                        send_and_wait("分支重新生成", "重新生成首答")
                        page.get_by_title("重新生成").last.click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("重新生成次答")
                        expect(loc(".thread .question")).to_have_count(1)
                        expect(loc(".versions").first).to_contain_text("2 / 2")
                        regen_cid = conversation_id()
                        regen_view = branches(regen_cid)
                        assert regen_view[0]["version_count"] == 2
                        assert regen_view[0]["version_position"] == 1
                        page.get_by_title("上一版本").first.click()
                        expect(loc(".versions").first).to_contain_text("1 / 2")
                        expect(loc(".thread .reply").last).to_contain_text("重新生成首答")
                        page.get_by_title("下一版本").first.click()
                        expect(loc(".thread .reply").last).to_contain_text("重新生成次答")

                        # 7. 版本化重试：新版本失败后重试仍绑定该位置的正确问题与版本。
                        new_conversation()
                        send_and_wait("分支版本重试", "版本首答")
                        page.get_by_title("重新生成").last.click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .fault").last).to_contain_text("模型服务不可用")
                        expect(loc(".versions").first).to_contain_text("2 / 2")
                        retry_cid = conversation_id()
                        fault_before = branches(retry_cid)
                        assert fault_before[0]["version_count"] == 2
                        composer.fill("重试保留的草稿")
                        loc(".thread .fault").last.locator("button").click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("版本重试成功")
                        expect(loc(".thread .question")).to_have_count(1)
                        expect(loc(".thread .question").first).to_have_text("分支版本重试")
                        expect(loc(".versions").first).to_contain_text("3 / 3")
                        expect(composer).to_have_value("重试保留的草稿")
                        retried = branches(retry_cid)
                        assert retried[0]["version_count"] == 3
                        assert retried[0]["version_position"] == 2
                        assert retried[0]["question"] == "分支版本重试"
                        assert retried[0]["answer"] == "版本重试成功"

                        # 7b. 单条失败消息的传统重试同样保留草稿。
                        new_conversation()
                        composer.fill("触发认证失败")
                        page.get_by_label("发送消息").click()
                        expect(loc(".thread .fault").last).to_contain_text("模型凭据异常")
                        composer.fill("认证失败草稿")
                        loc(".thread .fault").last.locator("button").click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("认证恢复后的回答")
                        expect(composer).to_have_value("认证失败草稿")

                        # 8. 断线不重发原业务 POST：拦截首条 SSE，之后自动重连完成。
                        new_conversation()
                        post_count = {"value": 0}
                        sse_calls: list[str | None] = []
                        sse_state = {"count": 0}

                        def on_request(request: Any) -> None:
                            if (
                                request.method == "POST"
                                and request.url.endswith("/messages")
                            ):
                                post_count["value"] += 1

                        def sse_route(route: Any, request: Any) -> None:
                            sse_calls.append(request.headers.get("last-event-id"))
                            sse_state["count"] += 1
                            if sse_state["count"] == 1:
                                route.abort()
                            else:
                                route.continue_()

                        page.on("request", on_request)
                        page.route("**/api/runs/*/events", sse_route)
                        send_and_wait("断线恢复测试", "断线恢复成功")
                        page.unroute("**/api/runs/*/events", sse_route)
                        page.remove_listener("request", on_request)
                        assert post_count["value"] == 1
                        assert len(sse_calls) >= 2
                        recovery_items = messages(conversation_id())
                        assert [(item["role"], item["content"]) for item in recovery_items] == [
                            ("user", "断线恢复测试"),
                            ("assistant", "断线恢复成功"),
                        ]

                        # 9. 停止后保留输入草稿与已输出正文。
                        new_conversation()
                        before = questions()
                        composer.fill("分支流式停止")
                        page.get_by_label("发送消息").click()
                        expect(loc(".thread .question")).to_have_count(before + 1)
                        expect(loc(".thread .reply").last).to_contain_text("分支片段一")
                        composer.fill("停止后保留的草稿")
                        page.get_by_label("停止生成").click()
                        expect(loc(".thread .halt").last).to_be_visible()
                        expect(loc(".thread .halt").last).to_have_text("已停止生成")
                        expect(composer).to_have_value("停止后保留的草稿")
                        expect(loc(".thread .reply").last).to_contain_text("分支片段一")
                        state.release_branch_stop.set()
                        page.wait_for_timeout(250)
                        expect(loc(".thread .reply").last).not_to_contain_text("不应出现")
                        assert page.get_by_label("发送消息").is_visible()
                        stop_cid = conversation_id()
                        deadline = time.monotonic() + 5
                        stopped_items: list[dict[str, Any]] = []
                        while time.monotonic() < deadline:
                            stopped_items = messages(stop_cid)
                            if any(
                                item["role"] == "assistant"
                                and item["status"] == "CANCELLED"
                                for item in stopped_items
                            ):
                                break
                            time.sleep(0.05)
                        assistant = next(
                            item for item in stopped_items if item["role"] == "assistant"
                        )
                        assert assistant["status"] == "CANCELLED"
                        assert assistant["content"] == "分支片段一"
                        assert loc(".thread .reply").last.inner_text().strip() == (
                            assistant["content"]
                        )

                        assert not errors, errors
                        browser.close()

            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert TEST_KEY not in log_text
            assert "Traceback" not in log_text
            print(
                "OK: branch edit/regenerate versions with followups and canvas snapshots, "
                "view-only switch, version feedback and copy, refresh restore, versioned retry, "
                "disconnect without duplicate POST, stop preserving draft and partial"
            )


if __name__ == "__main__":
    main()
