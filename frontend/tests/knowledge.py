from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from base64 import b64encode
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.core.config import Settings  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.importer import DEFAULT_SOURCE_DIR, import_knowledge  # noqa: E402
from app.rag.models import KnowledgeChunk, KnowledgeDocument  # noqa: E402

FIXED_CATEGORIES = [
    "购票服务",
    "退票与改签",
    "优惠与特殊票种",
    "行李与物品",
    "进站与乘车",
    "特殊运输情况",
]
STUDENT_URL = "https://kyfw.12306.cn/otn/gonggao/student.html"
HISTORICAL_VERSION = "2025-06-01"
HISTORICAL_CONTENT = "历史版本原文：学生优惠票每学年可购买四次单程票。"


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


def _seed_database(database_url: str) -> uuid.UUID:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok, summary
        assert summary.documents_inserted == 8
        assert summary.chunks_inserted == 68
        historical_id = uuid.uuid4()
        with database.session() as session:
            session.add(
                KnowledgeDocument(
                    id=historical_id,
                    source_url=STUDENT_URL,
                    title="学生",
                    publisher="中国铁路12306网站",
                    scope="学生票历史版本（端到端测试）",
                    version=HISTORICAL_VERSION,
                    effective_at=date(2025, 1, 1),
                    expires_at=date(2025, 12, 31),
                    verified_at=date(2026, 12, 20),
                    category="优惠与特殊票种",
                    keywords=["学生优惠票", "历史版本"],
                    content_hash="historical-e2e-2025-06-01",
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
        return historical_id
    finally:
        database.dispose()


@contextmanager
def _running_service(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    database_path = tmp_path / "knowledge-e2e.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    _seed_database(database_url)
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
            cwd=BACKEND,
            env=env,
            stdout=log_stream,
            stderr=subprocess.STDOUT,
        )
        try:
            _wait_health(base, log_path)
            yield base, database_path
        finally:
            _kill_tree(process)


def _assert_error(response: httpx.Response, status: int, code: str, part: str) -> None:
    assert response.status_code == status, response.text
    error = response.json()["error"]
    assert error["code"] == code
    assert part in error["message"]
    assert error["retryable"] is False
    assert error["request_id"]


def _verify_api(base: str, historical_id: uuid.UUID) -> None:
    with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
        listed = api.get("/api/knowledge")
        assert listed.status_code == 200
        body = listed.json()
        assert [item["name"] for item in body["categories"]] == FIXED_CATEGORIES
        assert body["total"] == 8
        items = {item["title"]: item for item in body["items"]}
        disabled = items["铁路旅客禁止、限制携带和托运物品目录"]
        assert disabled["available"] is False and disabled["unavailable_reason"]

        regulation = api.get(f"/api/knowledge/{items['铁路旅客运输规程']['id']}").json()
        chunks = regulation["chunks"]
        assert len(chunks) == 16
        assert [chunk["position"] for chunk in chunks] == list(range(1, 17))
        parent = next(
            chunk
            for chunk in chunks
            if "第五十条" in chunk["section"] and "项" not in chunk["section"]
        )
        third = next(chunk for chunk in chunks if "第三十三条" in chunk["section"])
        assert third["related_ids"] == [parent["id"]]
        assert len([chunk for chunk in chunks if chunk["parent_id"] == parent["id"]]) == 4

        disabled_detail = api.get(f"/api/knowledge/{disabled['id']}").json()
        assert disabled_detail["available"] is False
        assert disabled_detail["chunks"] == []
        assert disabled_detail["unavailable_reason"]

        student = items["学生"]
        current = api.get(f"/api/knowledge/{student['id']}").json()
        assert [version["version"] for version in current["versions"]] == [
            "2026-12-20",
            HISTORICAL_VERSION,
        ]
        old = api.get(
            f"/api/knowledge/{student['id']}", params={"version": HISTORICAL_VERSION}
        ).json()
        assert old["id"] == str(historical_id)
        assert old["available"] is False and "已失效" in old["unavailable_reason"]
        assert [chunk["content"] for chunk in old["chunks"]] == [HISTORICAL_CONTENT]

        _assert_error(
            api.get(f"/api/knowledge/{student['id']}", params={"version": "不存在"}),
            404,
            "NOT_FOUND",
            "指定版本",
        )
        _assert_error(
            api.get(f"/api/knowledge/{uuid.uuid4()}"), 404, "NOT_FOUND", "知识文档不存在"
        )
        _assert_error(
            api.get("/api/knowledge/not-a-uuid"), 422, "VALIDATION_ERROR", "请求参数不合法"
        )


def _assert_baseline(page, name: str) -> None:
    page.evaluate("document.fonts.ready")
    page.evaluate("Promise.all([...document.images].map(i=>i.decode().catch(()=>{})))")
    page.evaluate(
        "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))"
    )
    actual = page.screenshot()
    baseline = (Path(__file__).resolve().parent / "baselines" / f"{name}.png").read_bytes()
    if actual == baseline:
        return
    # Edge 渐变与圆角合成存在微小色差，检查平均偏差与明显变化像素。
    delta = page.evaluate(
        """async sources=>{
            const [a,b]=await Promise.all(sources.map(async src=>{
                const img=new Image()
                img.src='data:image/png;base64,'+src
                await img.decode()
                const ctx=new OffscreenCanvas(img.width,img.height).getContext('2d')
                ctx.drawImage(img,0,0)
                return ctx.getImageData(0,0,img.width,img.height).data
            }))
            let sum=0,large=0
            for(let j=0;j<a.length;j++){
                const d=Math.abs(a[j]-b[j])
                sum+=d
                if(d>20)large++
            }
            return [sum/(a.length*.75),large]
        }""",
        [b64encode(data).decode() for data in (baseline, actual)],
    )
    assert delta[0] < 0.25 and delta[1] < 30, (name, delta)


def _verify_page(base: str, historical_id: uuid.UUID) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(
            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
        )
        page.set_default_timeout(7000)
        errors: list[str] = []
        requests: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda request: requests.append(request.url))
        loc = page.locator
        label = page.get_by_label

        def button(text: str):
            return page.get_by_role("button", name=text, exact=True).first

        page.goto(f"{base}/", wait_until="networkidle")
        page.get_by_title("铁路知识", exact=True).click()
        expect(loc(".sxTabs")).to_contain_text("特殊运输情况")
        expect(loc(".sxDocs .sxList button")).to_have_count(8)
        assert loc(".sxTabs button").all_text_contents() == ["全部", *FIXED_CATEGORIES]
        assert any("/api/knowledge" in url for url in requests)
        expect(loc(".sxRead")).to_contain_text("车票的种类")
        expect(loc(".sxRead")).to_contain_text("生效日期：未标注")
        expect(loc(".sxRead")).to_contain_text("失效日期：未标注")
        expect(loc(".sxRead")).to_contain_text("核验日期：2026-12-20")
        assert loc(".sxRead a[href*='ticketType.html']").count() >= 1
        expect(loc(".sxTags")).to_contain_text("联程车票")

        # 正式页固定状态截图基准：全部分类、首条“车票的种类”已加载且无加载占位。
        expect(loc(".sxDocs .sxList button[aria-pressed=true]")).to_have_count(1)
        expect(loc(".sxRead .sxChunk")).to_have_count(7)
        expect(loc(".sx [role='status']")).to_have_count(0)
        page.mouse.move(0, 0)
        page.evaluate(
            "() => { const el = document.querySelector('.sx'); if (el) el.scrollTop = 0 }"
        )
        _assert_baseline(page, "knowledge-formal-1440x900")

        # 列表加载失败与重试。
        state = {"fail": True}

        def handle_list(route):
            if state["fail"]:
                state["fail"] = False
                route.fulfill(
                    status=503,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "error": {
                                "code": "SERVICE_UNAVAILABLE",
                                "message": "依赖服务暂不可用，请稍后重试",
                                "retryable": True,
                                "request_id": "req-knowledge-e2e",
                            }
                        },
                        ensure_ascii=False,
                    ),
                )
            else:
                route.continue_()

        page.route("**/api/knowledge?*", handle_list)
        button("退票与改签").click()
        expect(loc("[role='alert']")).to_contain_text("加载知识条目失败")
        button("重试").click()
        expect(loc(".sxDocs .sxList button")).to_have_count(2)
        expect(loc(".sxTabs button[aria-pressed=true]")).to_have_text("退票与改签")
        page.unroute("**/api/knowledge?*", handle_list)
        assert any("category=" in url for url in requests)

        loc(".sxDocs .sxList button").filter(has_text="售票窗口退票").click()
        expect(loc(".sxRead")).to_contain_text("哪些情况不办理退票")
        expect(loc(".sxRead")).to_contain_text("车票发站开车后")
        expect(loc(".sxRead .sxChunk")).to_have_count(6)
        expect(loc(".sxRead")).to_contain_text("退票费怎么收")

        # 分类浏览与未核验禁限带公告的不可用说明。
        button("行李与物品").click()
        expect(loc(".sxDocs .sxList button")).to_have_count(2)
        expect(loc(".sxDocs .sxList")).to_contain_text("不可用")
        loc(".sxDocs .sxList button").filter(
            has_text="铁路旅客禁止、限制携带和托运物品目录"
        ).click()
        expect(loc(".sxRead .sxNotice")).to_contain_text("该版本当前不可用")
        expect(loc(".sxRead .sxNotice")).to_contain_text("尚未完成人工核验")
        expect(loc(".sxRead")).to_contain_text("未展示原文片段")
        expect(loc(".sxRead .sxChunk")).to_have_count(0)
        expect(loc(".sxRead")).to_contain_text("生效日期：2022-07-01")
        expect(loc(".sxRead")).to_contain_text("失效日期：未标注")
        expect(loc(".sxRead")).to_contain_text("核验日期：未核验")

        # 中文关键词检索、原文、关键词与历史版本切换。
        label("铁路提问").fill("优惠资质核验")
        button("提问").click()
        expect(loc(".sxDocs .sxList button")).to_have_count(1)
        expect(loc(".sxDocs .sxList")).to_contain_text("学生")
        expect(loc(".sxRead")).to_contain_text("学生")
        expect(loc(".sxRead .sxChunk")).to_have_count(17)
        expect(loc(".sxRead")).to_contain_text("每学年（10月1日至次年9月30日）")
        expect(loc(".sxTags")).to_contain_text("优惠资质核验")
        assert loc(".sxRead a[href*='student.html']").count() >= 1
        expect(loc(".sxRead")).to_contain_text("生效日期：未标注")
        expect(loc(".sxRead")).to_contain_text("核验日期：2026-12-20")
        assert any("/api/knowledge?q=" in url for url in requests)
        assert any(url.endswith("/api/knowledge/ask") for url in requests), (
            "知识页提问统一走共享问答接口，不再由前端正则决定是否调用"
        )

        versions = loc(".sxVersions button")
        expect(versions).to_have_count(2)
        versions.filter(has_text=HISTORICAL_VERSION).click()
        expect(loc(".sxRead .sxNotice")).to_contain_text("已失效")
        expect(loc(".sxRead .sxNotice")).to_contain_text("历史原文")
        expect(loc(".sxRead .sxChunk")).to_have_count(1)
        expect(loc(".sxRead .sxChunkContent")).to_contain_text(HISTORICAL_CONTENT)
        assert any(f"version={HISTORICAL_VERSION}" in url for url in requests)
        versions.filter(has_text="2026-12-20").click()
        expect(loc(".sxRead .sxChunk")).to_have_count(17)
        expect(loc(".sxRead .sxNotice")).to_have_count(0)

        # 空结果不补造，可一键回到全部条款。
        label("铁路提问").fill("外星旅行")
        button("提问").click()
        expect(loc(".sx")).to_contain_text("未找到足够依据")
        expect(loc(".sxDocs")).to_have_count(0)
        button("查看全部条款").click()
        expect(loc(".sxDocs .sxList button")).to_have_count(8)

        # 1440x900 等视口下无横向溢出。
        for width, height in [(1280, 720), (1366, 768), (1440, 900), (1920, 1080)]:
            page.set_viewport_size({"width": width, "height": height})
            assert loc(".sx").evaluate("e => e.scrollWidth <= e.clientWidth")
            assert page.locator("body").evaluate("b => b.scrollWidth <= innerWidth")
        assert not errors, errors

        # 离线 file:// 原型保持既有七条示例与本地检索行为。
        offline = browser.new_page(
            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
        )
        offline.context.set_offline(True)
        offline.goto((FRONTEND / "dist" / "Studio-3.html").as_uri())
        offline.locator(".sx").wait_for()
        expect(offline.locator(".sxDocs .sxList button")).to_have_count(7)
        offline.get_by_label("铁路提问").fill("学生票核验")
        offline.get_by_role("button", name="提问", exact=True).click()
        expect(offline.locator(".sxRead")).to_contain_text("学生优惠")
        print(
            "OK: knowledge formal API + UI categories, search, chunks, keywords, versions, "
            "unavailable, empty, retry, layout, offline regression"
        )
        browser.close()


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-knowledge-") as temp_dir:
        tmp_path = Path(temp_dir)
        with _running_service(tmp_path) as (base, _database_path):
            with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
                items = api.get("/api/knowledge").json()["items"]
                student = next(item for item in items if item["title"] == "学生")
                historical = api.get(
                    f"/api/knowledge/{student['id']}", params={"version": HISTORICAL_VERSION}
                )
                historical_id = uuid.UUID(historical.json()["id"])
            _verify_api(base, historical_id)
            _verify_page(base, historical_id)


if __name__ == "__main__":
    main()
