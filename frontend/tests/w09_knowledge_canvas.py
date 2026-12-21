from __future__ import annotations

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
from app.rag.build_index import build_knowledge_index  # noqa: E402
from app.rag.importer import DEFAULT_SOURCE_DIR, import_knowledge  # noqa: E402
from app.railway.seed import seed_simulated_railway  # noqa: E402
from rag_retrieval_support import HashingEncoder  # noqa: E402

PLAN_TEXT = (
    "帮我规划两个人从武汉到上海往返，2027-01-08出发，2027-01-09返程，总预算2000元"
)


def _seed(database_url: str, index_dir: Path) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok, summary
        with database.session() as session:
            seed_simulated_railway(
                session, start_date=date(2027, 1, 8), end_date=date(2027, 1, 10)
            )
        build_knowledge_index(database, index_dir, HashingEncoder())
    finally:
        database.dispose()


def _verify(base: str) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(
            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
        )
        page.set_default_timeout(12000)
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        loc = page.locator
        label = page.get_by_label
        page.goto(f"{base}/", wait_until="networkidle")
        composer = loc("textarea[aria-label='出行需求']")

        def send(text: str) -> None:
            composer.fill(text)
            label("发送消息").click()
            expect(label("发送消息")).to_be_visible()

        # 1. 正式入口规划出行程并打开 ServerPlanner 行程画布。
        send(PLAN_TEXT)
        planner = loc("aside.planner[aria-label='行程画布']")
        expect(planner).to_be_visible()
        expect(planner).to_contain_text("版本 1")
        price_before = loc(".prDock b").inner_text()
        assert price_before.strip()

        # 2. 插问知识问题，回答带行内引用。
        send("学生优惠票怎么买？")
        reply = loc(".thread .reply").last
        expect(reply).to_contain_text("根据官方资料")
        citation = reply.locator(".ref").first
        expect(citation).to_be_visible()
        expect(planner).to_be_visible()
        composer.fill("来源关闭后保留的草稿")

        # 3. 点击引用打开来源阅读面板，替换原行程画布。
        citation.click()
        reader = loc("aside.reader[aria-label='来源阅读']")
        expect(reader).to_be_visible()
        expect(reader).to_contain_text("学生")
        expect(loc("aside.planner[aria-label='行程画布']")).to_have_count(0)

        # 4. 关闭来源后恢复原 ServerPlanner 画布，计划状态与草稿保留。
        reader.get_by_role("button", name="关闭来源").click()
        expect(loc("aside.reader[aria-label='来源阅读']")).to_have_count(0)
        expect(planner).to_be_visible()
        expect(planner).to_contain_text("版本 1")
        expect(loc(".prDock b")).to_have_text(price_before)
        expect(composer).to_have_value("来源关闭后保留的草稿")
        with httpx.Client(base_url=base, timeout=10.0, trust_env=False) as api:
            items = api.get("/api/conversations").json()["items"]
            detail = api.get(f"/api/conversations/{items[0]['id']}").json()
            canvas = detail["state"]["focus"]["last_canvas"]
            assert canvas["revision"] == 1
            assert detail["state"]["focus"]["active_plan"]["revision"] == 1
        assert not errors, errors
        browser.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w09-knowledge-canvas-") as temp_dir:
        tmp_path = Path(temp_dir)
        index_dir = tmp_path / "knowledge-index"
        with _mock_openai() as (mock_base_url, _state):
            with _running_service(
                tmp_path,
                mock_base_url,
                seed=lambda database_url: _seed(database_url, index_dir),
                knowledge_index_dir=index_dir,
            ) as (base, _database_path, _log_path):
                _verify(base)
        print(
            "OK: formal plan canvas, knowledge citation reader replaces canvas, "
            "closing source restores ServerPlanner with plan state and draft preserved"
        )


if __name__ == "__main__":
    main()
