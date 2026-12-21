from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import uuid
from datetime import date
from pathlib import Path

import httpx
from knowledge_qa_support import ask_response, citation_payload
from playwright.sync_api import expect, sync_playwright
from streaming_mock import TEST_KEY, _mock_openai, _running_service

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend"
for path in (BACKEND, BACKEND / "tests", FRONTEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.core.config import Settings  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.build_index import build_knowledge_index  # noqa: E402
from app.rag.importer import DEFAULT_SOURCE_DIR, import_knowledge  # noqa: E402
from app.rag.models import KnowledgeChunk, KnowledgeDocument  # noqa: E402
from rag_retrieval_support import HashingEncoder  # noqa: E402

STUDENT_URL = "https://kyfw.12306.cn/otn/gonggao/student.html"
HISTORICAL_VERSION = "2025-06-01"
HISTORICAL_CONTENT = "历史版本原文：学生优惠票每学年可购买四次单程票。"
QUESTIONS = {
    "rate": "开车前48小时以上退票费怎么收？",
    "student": "学生优惠票怎么买？",
    "follow": "那毕业生呢？",
    "empty": "量子纠缠是什么？",
    "forged": "伪造引用测试退票费怎么收？",
}


def _seed(database_url: str, index_dir: Path) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok, summary
        historical_id = uuid.uuid4()
        with database.session() as session:
            session.add(
                KnowledgeDocument(
                    id=historical_id,
                    source_url=STUDENT_URL,
                    title="学生",
                    publisher="中国铁路12306网站",
                    scope="学生票历史版本（知识问答端到端测试）",
                    version=HISTORICAL_VERSION,
                    effective_at=date(2025, 1, 1),
                    expires_at=date(2025, 12, 31),
                    verified_at=date(2026, 12, 20),
                    category="优惠与特殊票种",
                    keywords=["学生优惠票", "历史版本"],
                    content_hash="historical-knowledge-qa-2025-06-01",
                    enabled=True,
                    unavailable_reason=None,
                )
            )
            session.flush()
            session.add(
                KnowledgeChunk(
                    id=uuid.uuid4(),
                    document_id=historical_id,
                    parent_id=None,
                    section="常见问题 > 学生 > 历史版本",
                    position=1,
                    content=HISTORICAL_CONTENT,
                    related_ids=[],
                    location="问答 1（原文段落 1）",
                )
            )
        build_knowledge_index(database, index_dir, HashingEncoder())
    finally:
        database.dispose()


def _db_counts(database_path: Path) -> dict[str, int]:
    connection = sqlite3.connect(database_path)
    try:
        return {
            table: int(
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            )
            for table in ("conversations", "messages", "trips", "tool_executions")
        }
    finally:
        connection.close()


def _verify_api(base: str, database_path: Path) -> None:
    with httpx.Client(base_url=base, timeout=30.0, trust_env=False) as api:
        counts_before = _db_counts(database_path)
        rate = api.post(
            "/api/knowledge/ask", json={"question": QUESTIONS["rate"]}
        )
        assert rate.status_code == 200, rate.text
        rate_body = rate.json()
        assert rate_body["status"] == "ANSWERED", rate_body
        assert rate_body["answer"].count("[1](#ref1)") >= 1
        assert len(rate_body["citations"]) == 1
        citation = rate_body["citations"][0]
        assert citation["title"] == "售票窗口退票"
        assert citation["version"] == "2026-12-20"
        reader = api.get(citation["reader_url"])
        assert reader.status_code == 200
        assert any(
            chunk["id"] == citation["chunk_id"]
            for chunk in reader.json()["chunks"]
        )

        forged = api.post(
            "/api/knowledge/ask", json={"question": QUESTIONS["forged"]}
        )
        assert forged.status_code == 200, forged.text
        forged_body = forged.json()
        assert forged_body["status"] == "BLOCKED"
        assert forged_body["citations"] == []
        assert "[E9]" not in forged_body["answer"]

        ambiguous = api.post(
            "/api/knowledge/ask",
            json={"question": "列车已经开了还能退票吗？"},
        )
        assert ambiguous.status_code == 200, ambiguous.text
        ambiguous_body = ambiguous.json()
        assert ambiguous_body["status"] in {"CONFLICT", "NEEDS_CLARIFICATION"}
        assert ambiguous_body["citations"] == []

        follow = api.post(
            "/api/knowledge/ask",
            json={
                "question": "列车晚点了",
                "history": [
                    {"role": "user", "content": "列车已经开了还能退票吗？"},
                    {"role": "assistant", "content": ambiguous_body["answer"]},
                ],
            },
        )
        assert follow.status_code == 200, follow.text
        follow_body = follow.json()
        assert follow_body["status"] == "ANSWERED", follow_body
        assert follow_body["resolution"]["conditions"]["refund_reason"] == "列车晚点"
        assert follow_body["citations"]
        assert _db_counts(database_path) == counts_before


def _verify_page(
    base: str,
    database_path: Path,
    state: object,
    historical_id: str,
    historical_chunk_id: str,
) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(
            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
        )
        page.set_default_timeout(10000)
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        loc = page.locator
        label = page.get_by_label

        def button(text: str):
            return page.get_by_role("button", name=text, exact=True).first

        page.goto(f"{base}/", wait_until="networkidle")
        page.get_by_title("铁路知识", exact=True).click()
        expect(loc(".sxTabs")).to_contain_text("特殊运输情况")
        expect(loc(".sxAnswer")).to_have_count(0)

        # 1. 知识页正式提问 -> 加载/答复/行内引用悬停与点击回读。
        label("铁路提问").fill(QUESTIONS["rate"])
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("根据官方资料")
        expect(loc(".sxAnswer")).to_contain_text("已核验答复")
        ref = loc(".sxAnswer .ref").first
        expect(ref).to_be_visible()
        ref.hover()
        expect(loc(".sxAnswer .ref [role='tooltip']")).to_be_visible()
        expect(loc(".sxAnswer .ref [role='tooltip']")).to_contain_text("售票窗口退票")
        expect(loc(".sxAnswer .ref [role='tooltip']")).to_contain_text("2026-12-20")
        ref.click()
        expect(loc(".sxRead")).to_contain_text("售票窗口退票")
        expect(loc(".sxRead")).to_contain_text("退票费怎么收")
        expect(loc(".sxRead")).to_contain_text("按票价5%计")

        # 2. 学生优惠追问延续主题；回答仍带可信引用。
        label("铁路提问").fill(QUESTIONS["student"])
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("根据官方资料")
        label("铁路提问").fill(QUESTIONS["follow"])
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("毕业生")
        expect(loc(".sxAnswer .ref")).to_have_count(1)

        # 3. 证据不足：不补造引用，给出官方入口。
        label("铁路提问").fill(QUESTIONS["empty"])
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("未找到足够依据")
        expect(loc(".sxAnswer .ref")).to_have_count(0)
        expect(loc(".sxAnswer")).to_contain_text("12306")

        # 4. 失败与重试：首次 503 显示可诊断错误与重试按钮。
        fail_state = {"fail": True}

        def handle_ask(route):
            if fail_state["fail"]:
                fail_state["fail"] = False
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "error": {
                                "code": "SERVICE_UNAVAILABLE",
                                "message": "模型服务暂不可用，请稍后重试",
                                "retryable": True,
                                "request_id": "req-qa-retry",
                            }
                        },
                        ensure_ascii=False,
                    ),
                )
            else:
                route.continue_()

        page.route("**/api/knowledge/ask", handle_ask)
        label("铁路提问").fill("退票费怎么收？")
        button("提问").click()
        expect(loc(".sxAnswer[role='alert']")).to_contain_text("知识问答失败")
        expect(loc(".sxAnswer[role='alert']")).to_contain_text("模型服务暂不可用")
        loc(".sxAnswer[role='alert']").get_by_role(
            "button", name="重试", exact=True
        ).click()
        expect(loc(".sxAnswer")).not_to_have_attribute("role", "alert")
        expect(loc(".sxAnswer")).to_contain_text("根据官方资料")
        page.unroute("**/api/knowledge/ask", handle_ask)

        # 4b. 历史版本引用直接按原文档/版本回读，不因代表列表重置选择；
        # 已移除版本明确提示历史版本不可用。
        missing_id = str(uuid.uuid4())
        missing_citation = citation_payload(
            missing_id,
            str(uuid.uuid4()),
            "1999-01-01",
            "已移除版本",
            "已移除的历史版本摘要。",
        )

        def handle_history_ask(route):
            payload = route.request.post_data_json or {}
            question = payload.get("question", "")
            if question == "历史引用回读测试":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        ask_response(
                            "历史版本引用答复 [1](#ref1)",
                            citation_payload(
                                historical_id,
                                historical_chunk_id,
                                HISTORICAL_VERSION,
                                "学生",
                                HISTORICAL_CONTENT,
                            ),
                        ),
                        ensure_ascii=False,
                    ),
                )
            elif question == "不可用引用回读测试":
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        ask_response("已移除版本引用答复 [1](#ref1)", missing_citation),
                        ensure_ascii=False,
                    ),
                )
            else:
                route.continue_()

        page.route("**/api/knowledge/ask", handle_history_ask)
        label("铁路提问").fill("历史引用回读测试")
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("历史版本引用答复")
        loc(".sxAnswer .ref").first.click()
        expect(loc(".sxRead")).to_contain_text(HISTORICAL_CONTENT)
        expect(loc(".sxRead .sxNotice")).to_contain_text("已失效")
        expect(loc(".sxRead")).to_contain_text(HISTORICAL_VERSION)
        label("铁路提问").fill("不可用引用回读测试")
        button("提问").click()
        expect(loc(".sxAnswer")).to_contain_text("已移除版本引用答复")
        loc(".sxAnswer .ref").first.click()
        alert = loc(".sxRead [role='alert']")
        expect(alert).to_contain_text("引用的历史版本 1999-01-01")
        expect(alert).to_contain_text("不可用")
        expect(alert).to_contain_text("已移除版本")
        page.unroute("**/api/knowledge/ask", handle_history_ask)

        # 5. 正式聊天：知识问答引用、悬停预览、来源阅读面板与历史版本回读。
        page.goto(f"{base}/", wait_until="networkidle")
        composer = loc("textarea[aria-label='出行需求']")
        composer.fill(QUESTIONS["student"])
        page.get_by_label("发送消息").click()
        expect(page.get_by_label("发送消息")).to_be_visible()
        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
        expect(loc(".thread .source").last).to_contain_text("铁路知识来源")
        chat_ref = loc(".thread .reply").last.locator(".ref").first
        expect(chat_ref).to_be_visible()
        chat_ref.hover()
        expect(chat_ref.locator("[role='tooltip']")).to_contain_text("学生")
        chat_ref.click()
        reader = loc("aside.reader")
        expect(reader).to_be_visible()
        expect(reader).to_contain_text("学生")
        expect(reader).to_contain_text("核验日期：2026-12-20")
        expect(reader.locator("a[href*='student.html']")).to_have_count(1)
        reader.get_by_role("button", name=HISTORICAL_VERSION, exact=False).click()
        expect(reader.locator(".readerNotice")).to_contain_text("已失效")
        expect(reader.locator(".readerChunkContent")).to_contain_text(
            HISTORICAL_CONTENT
        )
        reader.get_by_role("button", name="关闭来源").click()
        expect(loc("aside.reader")).to_have_count(0)
        expect(loc(".thread .reply").last).to_be_visible()

        # 6. 伪造引用的回答在聊天中也只显示安全说明，不产生错误链接。
        source_count = loc(".thread .source").count()
        composer.fill(QUESTIONS["forged"])
        page.get_by_label("发送消息").click()
        expect(page.get_by_label("发送消息")).to_be_visible()
        expect(loc(".thread .reply").last).to_contain_text("未通过引用核验")
        expect(loc(".thread .reply").last.locator(".ref")).to_have_count(0)
        expect(loc(".thread .source")).to_have_count(source_count)
        messages = httpx.get(
            f"{base}/api/conversations", timeout=5.0, trust_env=False
        ).json()["items"]
        conversation_id = messages[0]["id"]
        persisted = httpx.get(
            f"{base}/api/conversations/{conversation_id}/messages",
            timeout=5.0,
            trust_env=False,
        ).json()["items"]
        assert persisted[-1]["citations"] == []

        # 7. 分支版本切换只恢复旧视图与旧引用，不重放模型/工具调用。
        # 来源阅读面板挂载聚焦关闭按钮一次，切换引用按钮时不抢焦点。
        page.get_by_title("新建对话").click()
        composer.fill("多引用退票费测试退票费怎么收？")
        page.get_by_label("发送消息").click()
        expect(page.get_by_label("发送消息")).to_be_visible()
        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
        expect(loc(".thread .reply").last.locator(".ref")).to_have_count(2)
        loc(".thread .reply").last.locator(".ref").first.click()
        reader = loc("aside.reader")
        expect(reader).to_be_visible()
        expect(reader.get_by_role("button", name="关闭来源")).to_be_focused()
        nav = reader.locator(".citationNav button")
        expect(nav).to_have_count(2)
        nav.nth(1).click()
        expect(nav.nth(1)).to_be_focused()
        expect(reader.get_by_role("button", name="关闭来源")).not_to_be_focused()
        page.keyboard.press("Escape")
        expect(loc("aside.reader")).to_have_count(0)

        page.get_by_title("新建对话").click()
        composer.fill(QUESTIONS["student"])
        page.get_by_label("发送消息").click()
        expect(page.get_by_label("发送消息")).to_be_visible()
        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
        old_reply = loc(".thread .reply").last.inner_text().strip()
        loc(".question").first.hover()
        page.get_by_title("编辑提问").first.click()
        page.get_by_label("编辑提问", exact=True).fill(QUESTIONS["rate"])
        page.get_by_text("保存并发送", exact=True).click()
        expect(page.get_by_label("发送消息")).to_be_visible()
        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
        new_reply = loc(".thread .reply").last.inner_text().strip()
        assert new_reply != old_reply
        requests_after_edit = len(state.requests)  # type: ignore[attr-defined]
        page.get_by_title("上一版本").first.click()
        expect(loc(".versions").first).to_contain_text("1 / 2")
        expect(loc(".thread .reply").last).to_contain_text("根据官方资料")
        assert loc(".thread .reply").last.inner_text().strip() == old_reply
        expect(loc(".thread .reply").last.locator(".ref")).to_have_count(1)
        assert len(state.requests) == requests_after_edit  # type: ignore[attr-defined]
        loc(".thread .reply").last.locator(".ref").first.click()
        expect(loc("aside.reader")).to_contain_text("学生")
        loc("aside.reader").get_by_role("button", name="关闭来源").click()
        expect(loc("aside.reader")).to_have_count(0)
        assert _db_counts(database_path)["trips"] == 0
        assert not errors, errors
        browser.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-knowledge-qa-") as temp_dir:
        tmp_path = Path(temp_dir)
        index_dir = tmp_path / "knowledge-index"
        with _mock_openai() as (mock_base_url, state):
            with _running_service(
                tmp_path,
                mock_base_url,
                seed=lambda database_url: _seed(database_url, index_dir),
                knowledge_index_dir=index_dir,
            ) as (base, database_path, log_path):
                _verify_api(base, database_path)
                with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                    items = api.get("/api/knowledge").json()["items"]
                    student = next(item for item in items if item["title"] == "学生")
                    historical = api.get(
                        f"/api/knowledge/{student['id']}",
                        params={"version": HISTORICAL_VERSION},
                    ).json()
                    historical_id = historical["id"]
                    historical_chunk_id = historical["chunks"][0]["id"]
                _verify_page(
                    base,
                    database_path,
                    state,
                    historical_id,
                    historical_chunk_id,
                )
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            assert TEST_KEY not in log_text
            assert "Traceback" not in log_text
        print(
            "OK: knowledge QA shared use case API + formal knowledge page and chat "
            "citations, hover preview, source reader with historical versions, "
            "no-evidence, error retry, forged citation safety, branch version restore"
        )


if __name__ == "__main__":
    main()
