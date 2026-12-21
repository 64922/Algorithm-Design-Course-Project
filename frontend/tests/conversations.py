from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Iterator

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from app.database.migrate import upgrade_database  # noqa: E402

SHANGHAI = timezone(timedelta(hours=8))
EXPECTED_TITLE = {
    "学生票怎么买？": "学生票怎么买？",
    "第一次坐高铁怎么进站": "第一次坐高铁怎么进站",
}


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def _wait_health(base: str, log_path: Path, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    with httpx.Client(timeout=2.0, trust_env=False) as client:
        while time.monotonic() < deadline:
            try:
                response = client.get(f"{base}/api/health")
                if response.status_code == 200:
                    return
            except httpx.HTTPError as error:
                last_error = error
            time.sleep(0.25)
    log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    raise AssertionError(f"等待正式服务超时：{last_error}\n{log[-2000:]}")


@contextmanager
def _running_service(tmp_path: Path) -> Iterator[tuple[str, Path, Path]]:
    database_path = tmp_path / "conversations-e2e.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    upgrade_database(database_url)
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["RAILMIND_DATABASE_URL"] = database_url
    env["RAILMIND_FRONTEND_DIST"] = str(FRONTEND / "dist")
    env["RAILMIND_NLP_MODEL_DIR"] = str(tmp_path / "missing" / "nlp")
    env["RAILMIND_KNOWLEDGE_INDEX_DIR"] = str(tmp_path / "missing" / "knowledge")
    env["RAILMIND_SPEECH_MODEL_DIR"] = str(tmp_path / "missing" / "speech")
    env["RAILMIND_HOST"] = "127.0.0.1"
    env["RAILMIND_PORT"] = str(port)
    env["RAILMIND_APP_MODE"] = "production"
    env["DEEPSEEK_API_KEY"] = ""
    for key in (
        "RAILWAY_API_KEY",
        "RAILWAY_JISU_APPKEY",
        "JISU_API_KEY",
        "JISU_APPKEY",
    ):
        env[key] = ""
    log_path = tmp_path / "uvicorn.log"
    if not (FRONTEND / "dist" / "RailMind.html").is_file():
        raise AssertionError("缺少前端构建，请先在 frontend 执行 npm run build")
    with log_path.open("wb") as log_stream:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                "1",
            ],
            cwd=ROOT / "backend",
            env=env,
            stdout=log_stream,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_health(base, log_path)
            yield base, database_path, log_path
        finally:
            _kill_tree(process)


def _shanghai_noon_utc_naive(days_ago: int) -> str:
    today = datetime.now(SHANGHAI).date()
    local = datetime.combine(
        today - timedelta(days=days_ago), datetime_time(12, 0), tzinfo=SHANGHAI
    )
    return local.astimezone(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


def _set_updated_at(database_path: Path, conversation_id: str, value: str) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (value, uuid.UUID(conversation_id).hex),
        )
        connection.commit()


def _set_conversation_state(
    database_path: Path,
    conversation_id: str,
    *,
    focus: dict[str, object],
    slots: dict[str, object],
    summary: str | None,
    result_refs: list[dict[str, object]],
) -> None:
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE conversation_states SET focus = ?, slots = ?, summary = ?, "
            "result_refs = ?, revision = 2 WHERE conversation_id = ?",
            (
                json.dumps(focus, ensure_ascii=False),
                json.dumps(slots, ensure_ascii=False),
                summary,
                json.dumps(result_refs, ensure_ascii=False),
                uuid.UUID(conversation_id).hex,
            ),
        )
        connection.commit()


def _assert_error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"]
    assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
    assert error["retryable"] is False
    assert error["request_id"]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-conversations-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _running_service(tmp_path) as (base, database_path, _log):
            with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                missing_id = uuid.uuid4()
                _assert_error(api.get(f"/api/conversations/{missing_id}"), 404, "NOT_FOUND")
                _assert_error(
                    api.patch(
                        f"/api/conversations/{missing_id}", json={"title": "不存在"}
                    ),
                    404,
                    "NOT_FOUND",
                )
                _assert_error(api.delete(f"/api/conversations/{missing_id}"), 404, "NOT_FOUND")
                _assert_error(
                    api.get(f"/api/conversations/{missing_id}/messages"), 404, "NOT_FOUND"
                )
                _assert_error(api.get("/api/conversations/not-a-uuid"), 422, "VALIDATION_ERROR")

                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="msedge")
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
                    )
                    page.set_default_timeout(6000)
                    errors: list[str] = []
                    requests: list[str] = []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    page.on("request", lambda request: requests.append(request.url))
                    loc = page.locator

                    page.goto(f"{base}/", wait_until="networkidle")
                    expect(loc(".recents .historyStatus")).to_contain_text("还没有会话")
                    assert loc(".recents .historyRow").count() == 0

                    def sidebar_button(title: str):
                        return loc(".recents .historyRow .history").filter(has_text=title)

                    def send_message(text: str) -> None:
                        loc("textarea[aria-label='出行需求']").fill(text)
                        page.get_by_label("发送消息").click()
                        page.wait_for_timeout(100)
                        expect(page.get_by_label("发送消息")).to_be_visible(timeout=15000)

                    def wait_title(text: str) -> None:
                        expected = EXPECTED_TITLE.get(
                            text,
                            " ".join(text.split())[:23] + "…"
                            if len(" ".join(text.split())) > 24
                            else " ".join(text.split()),
                        )
                        expect(sidebar_button(expected)).to_have_count(1)

                    def wait_terminal_branches(cid: str) -> None:
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            items = api.get(
                                f"/api/conversations/{cid}/branches"
                            ).json()["items"]
                            if all(
                                item["run_status"]
                                in {"COMPLETED", "CANCELLED", "FAILED"}
                                for item in items
                            ):
                                return
                            time.sleep(0.05)
                        raise AssertionError(f"执行未在预期时间内收敛：{cid}")

                    # 第一条会话：新建、POST 消息触发服务端自动标题与今天分组。
                    send_message("学生票怎么买？")
                    wait_title("学生票怎么买？")
                    expect(loc(".recents label")).to_have_text(["今天"])
                    expect(sidebar_button("新对话")).to_have_count(0)

                    # 会话内追问，验证消息顺序与标题保持。
                    send_message("那毕业生呢？")
                    deadline = time.monotonic() + 5
                    conversation_a_id = ""
                    while time.monotonic() < deadline:
                        items = api.get("/api/conversations").json()["items"]
                        if items and items[0]["title"] == "学生票怎么买？":
                            conversation_a_id = items[0]["id"]
                            messages = api.get(
                                f"/api/conversations/{conversation_a_id}/messages"
                            ).json()["items"]
                            if len(messages) == 2:
                                break
                        time.sleep(0.1)
                    assert conversation_a_id
                    messages = api.get(
                        f"/api/conversations/{conversation_a_id}/messages"
                    ).json()["items"]
                    assert [item["content"] for item in messages] == [
                        "学生票怎么买？",
                        "那毕业生呢？",
                    ]
                    wait_terminal_branches(conversation_a_id)
                    expect(sidebar_button("学生票怎么买？")).to_have_count(1)

                    # 新建第二条会话，验证独立标题与分组。
                    page.get_by_title("新建对话").click()
                    send_message("第一次坐高铁怎么进站")
                    wait_title("第一次坐高铁怎么进站")
                    assert loc(".recents .historyRow").count() == 2
                    items = api.get("/api/conversations").json()["items"]
                    conversation_b_id = next(
                        item["id"]
                        for item in items
                        if item["title"] == "第一次坐高铁怎么进站"
                    )
                    wait_terminal_branches(conversation_b_id)

                    # 会话间隔离：切换查看各自消息。
                    sidebar_button("学生票怎么买？").click()
                    expect(loc(".thread .question")).to_have_count(2)
                    expect(loc(".thread .question").first).to_have_text("学生票怎么买？")
                    expect(loc(".thread")).not_to_contain_text("第一次坐高铁怎么进站")
                    sidebar_button("第一次坐高铁怎么进站").click()
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(loc(".thread .question")).to_contain_text("第一次坐高铁怎么进站")
                    expect(loc(".thread")).not_to_contain_text("学生票怎么买？")

                    # 服务端中文搜索：搜索结果来自 REST，并记录真实 q 请求。
                    page.get_by_title("搜索会话").click()
                    dialog = page.get_by_role("dialog")
                    search_input = dialog.get_by_placeholder("搜索最近对话")
                    search_input.fill("学生")
                    expect(dialog.locator("button.history")).to_have_count(1)
                    expect(dialog.locator("button.history")).to_contain_text("学生票怎么买？")
                    assert any("/api/conversations?q=" in url for url in requests)
                    search_input.fill("不存在")
                    expect(dialog).to_contain_text("没有匹配的对话")
                    search_input.fill("进站")
                    expect(dialog.locator("button.history")).to_have_count(1)
                    expect(dialog.locator("button.history")).to_contain_text("第一次坐高铁怎么进站")
                    search_input.fill("学生")
                    dialog.locator("button.history").click()
                    expect(page.get_by_role("dialog")).to_have_count(0)
                    expect(loc(".thread .question")).to_have_count(2)

                    # 重命名并刷新，验证持久化、恢复消息与隔离。
                    row_a = loc(".recents .historyRow").filter(has_text="学生票怎么买？")
                    row_a.hover()
                    row_a.locator(".more").click()
                    page.get_by_text("重命名", exact=True).click()
                    modal = page.get_by_role("dialog")
                    modal.get_by_label("会话名称").fill("学生票咨询记录")
                    modal.get_by_role("button", name="确认重命名").click()
                    expect(sidebar_button("学生票咨询记录")).to_have_count(1)
                    expect(page.get_by_role("dialog")).to_have_count(0)
                    renamed = api.get(f"/api/conversations/{conversation_a_id}").json()
                    assert renamed["title"] == "学生票咨询记录"

                    # 会话详情返回只读 state，且跨会话严格隔离（通过页面 fetch 核对）。
                    _set_conversation_state(
                        database_path,
                        conversation_a_id,
                        focus={"active_plan_id": "plan-w02"},
                        slots={"origin": "武汉", "destination": "上海"},
                        summary="会话 A 的独立焦点",
                        result_refs=[{"kind": "plan", "id": "plan-w02"}],
                    )
                    state_snapshot = page.evaluate(
                        """async ({a, b}) => {
                          const [ra, rb] = await Promise.all([
                            fetch(`/api/conversations/${a}`),
                            fetch(`/api/conversations/${b}`),
                          ]);
                          return {a: await ra.json(), b: await rb.json()};
                        }""",
                        {"a": conversation_a_id, "b": conversation_b_id},
                    )
                    assert state_snapshot["a"]["state"] == {
                        "focus": {"active_plan_id": "plan-w02"},
                        "slots": {"origin": "武汉", "destination": "上海"},
                        "summary": "会话 A 的独立焦点",
                        "result_refs": [{"kind": "plan", "id": "plan-w02"}],
                        "revision": 2,
                    }
                    assert state_snapshot["b"]["state"] == {
                        "focus": {},
                        "slots": {},
                        "summary": None,
                        "result_refs": [],
                        "revision": 1,
                    }

                    page.reload(wait_until="networkidle")
                    expect(sidebar_button("学生票咨询记录")).to_have_count(1)
                    expect(sidebar_button("第一次坐高铁怎么进站")).to_have_count(1)
                    sidebar_button("学生票咨询记录").click()
                    expect(loc(".thread .question")).to_have_count(2)
                    expect(loc(".thread .question").first).to_have_text("学生票怎么买？")
                    expect(loc(".thread .question").last).to_have_text("那毕业生呢？")
                    expect(loc(".thread .pendingReply")).to_have_count(0)
                    expect(loc(".thread .fault")).to_have_count(2)
                    expect(loc(".thread .fault").first).to_contain_text("模型尚未配置")
                    expect(loc(".thread .source")).to_have_count(0)
                    expect(loc(".thread")).not_to_contain_text("仅凭出发地和目的地")
                    sidebar_button("第一次坐高铁怎么进站").click()
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(loc(".thread .question")).to_contain_text("第一次坐高铁怎么进站")
                    expect(loc(".thread")).not_to_contain_text("学生票怎么买？")
                    expect(loc(".thread .pendingReply")).to_have_count(0)
                    expect(loc(".thread .fault")).to_have_count(1)
                    expect(loc(".thread .source")).to_have_count(0)

                    # 通过真实 API 创建额外会话并设置上海日期：1 天前、3 天前、10 天前。
                    yesterday = api.post(
                        "/api/conversations", json={"title": "北京旅行咨询"}
                    ).json()
                    three_days = api.post(
                        "/api/conversations", json={"title": "三天前规划"}
                    ).json()
                    older = api.post(
                        "/api/conversations", json={"title": "去年夏天行程"}
                    ).json()
                    older_message = api.post(
                        f"/api/conversations/{older['id']}/messages",
                        json={
                            "client_message_id": "older-persisted-1",
                            "content": "去年夏天的旧问题",
                            "source": "text",
                        },
                    )
                    assert older_message.status_code == 202
                    wait_terminal_branches(older["id"])
                    _set_updated_at(database_path, yesterday["id"], _shanghai_noon_utc_naive(1))
                    _set_updated_at(database_path, three_days["id"], _shanghai_noon_utc_naive(3))
                    _set_updated_at(database_path, older["id"], _shanghai_noon_utc_naive(10))

                    # 超过 7 天的会话不在默认侧栏，但服务端搜索可查且可打开读取持久化消息。
                    assert api.get("/api/conversations", params={"q": "去年"}).json()["items"][
                        0
                    ]["title"] == "去年夏天行程"
                    page.get_by_title("搜索会话").click()
                    dialog = page.get_by_role("dialog")
                    dialog.get_by_placeholder("搜索最近对话").fill("去年")
                    expect(dialog.locator("button.history")).to_have_count(1)
                    expect(dialog.locator("button.history")).to_contain_text("去年夏天行程")
                    dialog.locator("button.history").click()
                    expect(page.get_by_role("dialog")).to_have_count(0)
                    expect(loc(".thread .question")).to_have_count(1)
                    expect(loc(".thread .question")).to_contain_text("去年夏天的旧问题")
                    expect(loc(".thread .pendingReply")).to_have_count(0)
                    expect(loc(".thread .fault")).to_have_count(1)
                    expect(loc(".thread")).not_to_contain_text("学生票怎么买？")
                    expect(sidebar_button("去年夏天行程")).to_have_count(0)

                    # 不刷新时服务端搜索也能找到后端新建的会话。
                    page.get_by_title("搜索会话").click()
                    dialog = page.get_by_role("dialog")
                    dialog.get_by_placeholder("搜索最近对话").fill("北京")
                    expect(dialog.locator("button.history")).to_have_count(1)
                    expect(dialog.locator("button.history")).to_contain_text("北京旅行咨询")
                    page.keyboard.press("Escape")
                    expect(page.get_by_role("dialog")).to_have_count(0)

                    page.reload(wait_until="networkidle")
                    expect(loc(".recents label")).to_have_text(["今天", "昨天", "过去七天"])
                    groups = loc(".recents > div")
                    today_group = groups.filter(has=loc("label", has_text="今天"))
                    yesterday_group = groups.filter(has=loc("label", has_text="昨天"))
                    older_group = groups.filter(has=loc("label", has_text="过去七天"))
                    expect(today_group.locator(".historyRow")).to_have_count(2)
                    expect(yesterday_group.locator(".historyRow")).to_have_count(1)
                    expect(yesterday_group).to_contain_text("北京旅行咨询")
                    expect(older_group.locator(".historyRow")).to_have_count(1)
                    expect(older_group).to_contain_text("三天前规划")
                    expect(loc(".recents")).not_to_contain_text("去年夏天行程")

                    # 外部删除后的陈旧条目打开时显示错误并刷新列表（未知 ID 的前端行为）。
                    deleted_external = api.delete(f"/api/conversations/{yesterday['id']}")
                    assert deleted_external.status_code == 204
                    assert deleted_external.content == b""
                    _assert_error(
                        api.get(f"/api/conversations/{yesterday['id']}"), 404, "NOT_FOUND"
                    )
                    sidebar_button("北京旅行咨询").click()
                    expect(loc(".app > div[role='status']")).to_contain_text("会话不存在或已被删除")
                    expect(sidebar_button("北京旅行咨询")).to_have_count(0)

                    # 界面删除会话并刷新，确认服务端持久化清理。
                    row_b = loc(".recents .historyRow").filter(
                        has_text="第一次坐高铁怎么进站"
                    )
                    row_b.hover()
                    row_b.locator(".more").click()
                    page.get_by_text("删除", exact=True).click()
                    modal = page.get_by_role("dialog")
                    expect(modal).to_contain_text("删除后无法恢复")
                    modal.get_by_role("button", name="确认删除").click()
                    expect(sidebar_button("第一次坐高铁怎么进站")).to_have_count(0)
                    expect(page.get_by_role("dialog")).to_have_count(0)
                    _assert_error(
                        api.get(f"/api/conversations/{conversation_b_id}"), 404, "NOT_FOUND"
                    )

                    page.reload(wait_until="networkidle")
                    expect(sidebar_button("第一次坐高铁怎么进站")).to_have_count(0)
                    expect(sidebar_button("学生票咨询记录")).to_have_count(1)
                    expect(sidebar_button("三天前规划")).to_have_count(1)
                    expect(sidebar_button("去年夏天行程")).to_have_count(0)
                    sidebar_button("学生票咨询记录").click()
                    expect(loc(".thread .question")).to_have_count(2)
                    assert not errors, errors

                    print(
                        "OK: conversations formal service, empty state, auto title, "
                        "Asia/Shanghai grouping (hidden >7d), server search, rename, delete, "
                        "persisted-only restore without fabricated replies, read-only state "
                        "isolation, unknown id 404"
                    )
                    browser.close()


if __name__ == "__main__":
    main()
