from __future__ import annotations

import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright
from streaming_mock import TEST_KEY, _mock_openai, _running_service


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-streaming-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, state):
            with _running_service(tmp_path, mock_base_url) as (base, _db, log_path):
                with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                    with sync_playwright() as pw:
                        browser = pw.chromium.launch(channel="msedge")
                        page = browser.new_page(
                            viewport={"width": 1440, "height": 900},
                            reduced_motion="reduce",
                        )
                        page.set_default_timeout(8000)
                        errors: list[str] = []
                        page.on("pageerror", lambda exc: errors.append(str(exc)))
                        loc = page.locator
                        composer = loc("textarea[aria-label='出行需求']")

                        page.goto(f"{base}/", wait_until="networkidle")

                        def messages() -> list[dict[str, Any]]:
                            items = api.get("/api/conversations").json()["items"]
                            assert items
                            response = api.get(
                                f"/api/conversations/{items[0]['id']}/messages"
                            )
                            assert response.status_code == 200
                            return list(response.json()["items"])

                        def questions() -> int:
                            return loc(".thread .question").count()

                        def send_and_wait(text: str) -> None:
                            before = questions()
                            composer.fill(text)
                            page.get_by_label("发送消息").click()
                            expect(loc(".thread .question")).to_have_count(before + 1)
                            expect(page.get_by_label("发送消息")).to_be_visible()

                        # 1. 受控流式回复：先显示首段，进度折叠来自真实 task 事件，放行后完成。
                        composer.fill("流式测试")
                        page.get_by_label("发送消息").click()
                        expect(loc(".thread .question").last).to_have_text("流式测试")
                        expect(page.get_by_label("停止生成")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("第一段流式")
                        expect(loc(".thread .reply").last).not_to_contain_text("第二段完成")
                        progress = loc(".thread .progress").last
                        expect(progress.locator("button")).to_contain_text("生成回复")
                        progress.locator("button").click()
                        expect(progress.locator("li")).to_have_count(1)
                        expect(progress.locator("li")).to_contain_text("生成回复")
                        expect(progress.locator("li")).to_contain_text("进行中")
                        state.release_flow.set()
                        expect(loc(".thread .reply").last).to_contain_text("第二段完成")
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(progress.locator("button")).to_contain_text("已完成 1 项操作")
                        expect(progress.locator("ol")).to_be_hidden()
                        stream_items = messages()
                        assert [(item["role"], item["content"]) for item in stream_items] == [
                            ("user", "流式测试"),
                            ("assistant", "第一段流式第二段完成"),
                        ]
                        assert stream_items[1]["status"] == "COMPLETED"
                        assert stream_items[1]["citations"] == []

                        # 2. 多轮上下文：服务端向模型传入历史 user/assistant 消息。
                        send_and_wait("多轮第一问")
                        first_reply = loc(".thread .reply").last
                        expect(first_reply).to_contain_text("第一问回答：武汉到上海。")
                        send_and_wait("多轮第二问")
                        second_reply = loc(".thread .reply").last
                        expect(second_reply).to_contain_text("第二问回答：已收到上下文。")
                        second_turn_request = next(
                            request
                            for request in reversed(state.requests)
                            if request["messages"][-1]["content"] == "多轮第二问"
                        )
                        roles = [item["role"] for item in second_turn_request["messages"]]
                        assert roles == ["system", "user", "assistant", "user", "assistant", "user"]
                        assert second_turn_request["messages"][1]["content"] == "流式测试"
                        assert (
                            second_turn_request["messages"][2]["content"]
                            == "第一段流式第二段完成"
                        )
                        assert (
                            second_turn_request["messages"][4]["content"]
                            == "第一问回答：武汉到上海。"
                        )

                        # 3. Markdown 渲染与外部 HTML 不执行。
                        send_and_wait("Markdown测试")
                        reply = loc(".thread .reply").last
                        expect(reply.locator("strong")).to_have_text("粗体回答")
                        expect(reply.locator("table")).to_be_visible()
                        expect(reply.locator("li")).to_have_count(2)
                        expect(reply.locator("script")).to_have_count(0)
                        expect(reply.locator("img")).to_have_count(0)
                        assert page.evaluate("window.__htmlExecuted") is None

                        # 4. 停止生成：调用后端 cancel，保留已生成正文并显示已停止。
                        state.release_stop.clear()
                        composer.fill("停止测试")
                        page.get_by_label("发送消息").click()
                        expect(loc(".thread .question").last).to_have_text("停止测试")
                        expect(loc(".thread .reply").last).to_contain_text("停止片段一")
                        page.get_by_label("停止生成").click()
                        expect(loc(".thread .halt").last).to_be_visible()
                        expect(loc(".thread .halt").last).to_have_text("已停止生成")
                        expect(loc(".thread .reply").last).to_contain_text("停止片段一")
                        stopped_progress = loc(".thread .progress").last
                        expect(stopped_progress.locator("button")).to_contain_text("已停止")
                        expect(stopped_progress.locator("button")).not_to_contain_text("已完成")
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        state.release_stop.set()
                        page.wait_for_timeout(300)
                        expect(loc(".thread .reply").last).not_to_contain_text("不应出现")
                        deadline = time.monotonic() + 5
                        stopped_items: list[dict[str, Any]] = []
                        while time.monotonic() < deadline:
                            stopped_items = messages()
                            found = [
                                item
                                for item in stopped_items
                                if item["role"] == "assistant" and item["content"] == "停止片段一"
                            ]
                            if found:
                                break
                            time.sleep(0.05)
                        stopped_assistant = next(
                            item for item in stopped_items
                            if item["role"] == "assistant" and item["content"] == "停止片段一"
                        )
                        assert stopped_assistant["status"] == "CANCELLED"
                        expect(loc(".thread .reply").last).to_have_text(
                            stopped_assistant["content"]
                        )
                        assert (
                            loc(".thread .reply").last.inner_text().strip()
                            == stopped_assistant["content"]
                        )

                        # 5. 凭据错误可诊断、不泄密；重试作为新消息重发并成功。
                        send_and_wait("触发认证失败")
                        fault = loc(".thread .fault").last
                        expect(fault).to_be_visible()
                        expect(fault).to_contain_text("模型凭据异常")
                        expect(fault).to_contain_text("凭据")
                        expect(fault.locator("button")).to_be_visible()
                        assert TEST_KEY not in page.content()
                        assert state.auth_attempts == 1
                        failed_messages = messages()
                        assert [
                            item["role"]
                            for item in failed_messages
                            if item["content"] == "触发认证失败"
                        ] == ["user"]
                        fault.locator("button").click()
                        expect(loc(".thread .reply").last).to_contain_text("认证恢复后的回答")
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        assert state.auth_attempts == 2
                        retried_items = messages()
                        auth_contents = [
                            (item["role"], item.get("status"))
                            for item in retried_items
                            if item["content"] == "触发认证失败"
                        ]
                        assert auth_contents == [
                            ("user", "COMPLETED"),
                            ("user", "COMPLETED"),
                        ]
                        assert any(
                            item["role"] == "assistant"
                            and item["content"] == "认证恢复后的回答"
                            for item in retried_items
                        )

                        # 6. Shift+Enter 多行与中文输入法组合 Enter 不提交。
                        before = questions()
                        composer.fill("第一行")
                        page.keyboard.press("Shift+Enter")
                        page.keyboard.type("第二行")
                        expect(composer).to_have_value("第一行\n第二行")
                        page.evaluate(
                            """() => {
                              const el = document.querySelector("textarea[aria-label='出行需求']");
                              el.dispatchEvent(new KeyboardEvent('keydown', {
                                key: 'Enter', isComposing: true, bubbles: true, cancelable: true,
                              }));
                            }"""
                        )
                        expect(loc(".thread .question")).to_have_count(before)
                        expect(composer).to_have_value("第一行\n第二行")
                        page.keyboard.press("Enter")
                        expect(loc(".thread .question").last).to_contain_text("第一行")
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        expect(loc(".thread .reply").last).to_contain_text("模拟回复：")
                        expect(loc(".thread .reply").last).to_contain_text("第二行")

                        # 7. 上翻停止跟随：滚动到顶部后新增量不改变滚动位置，回到最新消息恢复。
                        state.release_scroll.clear()
                        composer.fill("滚动测试")
                        page.get_by_label("发送消息").click()
                        expect(loc(".thread .question").last).to_have_text("滚动测试")
                        expect(loc(".thread .reply").last).to_contain_text("第30行")
                        scroller = loc(".chat .scroll")
                        expect(scroller).to_be_visible()
                        scroller.evaluate("el => { el.scrollTop = 0 }")
                        expect(page.get_by_title("回到最新消息")).to_be_visible()
                        assert scroller.evaluate("el => el.scrollTop") < 20
                        state.release_scroll.set()
                        expect(loc(".thread .reply").last).to_contain_text("滚动后续增量")
                        assert scroller.evaluate("el => el.scrollTop") < 50
                        expect(page.get_by_title("回到最新消息")).to_be_visible()
                        page.get_by_title("回到最新消息").click()
                        expect(page.get_by_label("发送消息")).to_be_visible()
                        page.wait_for_function(
                            """() => {
                              const el = document.querySelector('.chat .scroll');
                              return el && el.scrollHeight - el.scrollTop - el.clientHeight < 44;
                            }"""
                        )

                        # 8. 刷新后打开已有会话，从持久化消息恢复 user/assistant。
                        page.reload(wait_until="networkidle")
                        sidebar = loc(".recents .historyRow .history").filter(
                            has_text="流式测试"
                        )
                        expect(sidebar).to_have_count(1)
                        sidebar.click()
                        expect(loc(".thread .question").first).to_have_text("流式测试")
                        expect(loc(".thread .reply").first).to_contain_text(
                            "第一段流式第二段完成"
                        )
                        expect(loc(".thread")).to_contain_text("第一问回答：武汉到上海。")
                        expect(loc(".thread")).to_contain_text("第二问回答：已收到上下文。")
                        expect(loc(".thread")).to_contain_text("认证恢复后的回答")
                        expect(loc(".thread .halt")).to_have_count(1)
                        expect(loc(".thread .pendingReply")).to_have_count(0)
                        expect(loc(".thread .fault")).to_have_count(1)
                        expect(loc(".thread .fault")).to_contain_text("模型凭据异常")
                        assert loc(".thread .reply strong").filter(
                            has_text="粗体回答"
                        ).count() >= 1
                        expect(page.get_by_label("发送消息")).to_be_visible()

                        assert not errors, errors
                        browser.close()

            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert TEST_KEY not in log_text
            assert "Traceback" not in log_text
            print(
                "OK: streaming formal chat, progress fold, multi-turn context, "
                "markdown with no HTML execution, stop preserving partial, auth failure "
                "diagnostic with retry, IME/multiline, scroll follow, refresh restore"
            )


if __name__ == "__main__":
    main()
