from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import expect, sync_playwright
from streaming_mock import TEST_KEY, _mock_openai, _running_service


def _conversation_id(base: str, title: str) -> str:
    items = httpx.get(f"{base}/api/conversations", timeout=5.0, trust_env=False).json()[
        "items"
    ]
    return next(item["id"] for item in items if item["title"] == title)


def _api_messages(base: str, cid: str) -> list[dict[str, Any]]:
    response = httpx.get(
        f"{base}/api/conversations/{cid}/messages", timeout=5.0, trust_env=False
    )
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def _db_run_count(database_path: Path, cid: str) -> int:
    connection = sqlite3.connect(database_path)
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM agent_runs WHERE conversation_id = ?",
            (uuid.UUID(cid).hex,),
        ).fetchone()
        return int(row[0])
    finally:
        connection.close()


def _wait_run_terminal(base: str, cid: str, index: int = 0) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        items = httpx.get(
            f"{base}/api/conversations/{cid}/branches", timeout=5.0, trust_env=False
        ).json()["items"]
        if len(items) > index:
            last = items[index]
            if last["run_status"] in {"COMPLETED", "CANCELLED", "FAILED"}:
                return last
        time.sleep(0.05)
    raise AssertionError(f"执行未收敛：{last}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w07-review-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _mock_openai() as (mock_base_url, state):
            with _running_service(tmp_path, mock_base_url) as (
                base,
                database_path,
                log_path,
            ):
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge")
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 900},
                        reduced_motion="reduce",
                    )
                    page.set_default_timeout(10000)
                    errors: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    loc = page.locator
                    composer = loc("textarea[aria-label='出行需求']")
                    page.goto(f"{base}/", wait_until="networkidle")

                    # 1. 服务端已创建但响应丢失：重试复用同一 client_message_id，
                    # 只产生一条消息与一次执行，不重复副作用。
                    message_bodies: list[dict[str, Any]] = []
                    drop_message = {"enabled": True}

                    def message_route(route: Any, request: Any) -> None:
                        if (
                            request.method == "POST"
                            and "/api/conversations/" in request.url
                            and request.url.endswith("/messages")
                        ):
                            message_bodies.append(
                                json.loads(request.post_data or "{}")
                            )
                            if drop_message["enabled"]:
                                drop_message["enabled"] = False
                                route.fetch()
                                route.abort()
                                return
                        route.continue_()

                    page.route("**/api/conversations/*/messages", message_route)
                    composer.fill("响应丢失恢复测试")
                    page.get_by_label("发送消息").click()
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(loc(".thread .fault")).to_contain_text("无法连接")
                    expect(page.get_by_label("发送消息")).to_be_visible()
                    cid = _conversation_id(base, "响应丢失恢复测试")
                    assert _wait_run_terminal(base, cid)["run_status"] == "COMPLETED"
                    loc(".thread .fault").locator("button").click()
                    expect(page.get_by_label("发送消息")).to_be_visible()
                    expect(loc(".thread .reply").last).to_contain_text(
                        "模拟回复：响应丢失恢复测试"
                    )
                    expect(loc(".thread .question")).to_have_count(1)
                    assert len(message_bodies) == 2, message_bodies
                    assert (
                        message_bodies[0]["client_message_id"]
                        == message_bodies[1]["client_message_id"]
                    )
                    assert message_bodies[0]["content"] == "响应丢失恢复测试"
                    assert message_bodies[1]["content"] == "响应丢失恢复测试"
                    items = _api_messages(base, cid)
                    assert [(item["role"], item["content"]) for item in items] == [
                        ("user", "响应丢失恢复测试"),
                        ("assistant", "模拟回复：响应丢失恢复测试"),
                    ]
                    assert _db_run_count(database_path, cid) == 1

                    # 2. 编辑版本提交响应丢失后重试：复用同一幂等键，版本数与执行数不翻倍。
                    page.get_by_title("新建对话").click()
                    composer.fill("版本基础测试")
                    page.get_by_label("发送消息").click()
                    expect(page.get_by_label("发送消息")).to_be_visible()
                    expect(loc(".thread .reply").last).to_contain_text(
                        "模拟回复：版本基础测试"
                    )
                    version_bodies: list[dict[str, Any]] = []
                    drop_version = {"enabled": True}

                    def version_route(route: Any, request: Any) -> None:
                        if request.method == "POST" and request.url.endswith("/versions"):
                            version_bodies.append(json.loads(request.post_data or "{}"))
                            if drop_version["enabled"]:
                                drop_version["enabled"] = False
                                route.fetch()
                                route.abort()
                                return
                        route.continue_()

                    page.route(
                        "**/api/conversations/*/messages/*/versions", version_route
                    )
                    loc(".question").first.hover()
                    page.get_by_title("编辑提问").first.click()
                    page.get_by_label("编辑提问", exact=True).fill("版本响应丢失测试")
                    page.get_by_text("保存并发送", exact=True).click()
                    expect(page.get_by_label("发送消息")).to_be_visible()
                    expect(loc(".thread .question").first).to_have_text("版本响应丢失测试")
                    expect(loc(".thread .fault")).to_contain_text("无法连接")
                    version_cid = _conversation_id(base, "版本基础测试")
                    branch = _wait_run_terminal(base, version_cid)
                    assert branch["question"] == "版本响应丢失测试"
                    assert branch["run_status"] == "COMPLETED"
                    loc(".thread .fault").locator("button").click()
                    expect(page.get_by_label("发送消息")).to_be_visible()
                    expect(loc(".thread .reply").last).to_contain_text(
                        "模拟回复：版本响应丢失测试"
                    )
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(loc(".versions").first).to_contain_text("2 / 2")
                    assert len(version_bodies) == 2, version_bodies
                    assert (
                        version_bodies[0]["client_message_id"]
                        == version_bodies[1]["client_message_id"]
                    )
                    assert version_bodies[0]["action"] == "EDIT"
                    assert version_bodies[0]["content"] == "版本响应丢失测试"
                    final_branch = _wait_run_terminal(base, version_cid)
                    assert final_branch["version_count"] == 2
                    assert final_branch["answer"] == "模拟回复：版本响应丢失测试"
                    version_items = _api_messages(base, version_cid)
                    assert [item["role"] for item in version_items] == [
                        "user",
                        "assistant",
                        "user",
                        "assistant",
                    ]
                    assert _db_run_count(database_path, version_cid) == 2
                    assert not errors, errors
                    browser.close()

            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert TEST_KEY not in log_text
            assert "Traceback" not in log_text
        print(
            "OK: lost POST response retry reuses client_message_id for message and "
            "version edit without duplicate message or run; UI stays single logical turn"
        )


if __name__ == "__main__":
    main()
