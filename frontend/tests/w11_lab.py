from __future__ import annotations

import hashlib
import json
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

OUT = ROOT / "frontend" / "test-results"
OUT.mkdir(parents=True, exist_ok=True)


def _record(experiment_id: str, group: str, name: str, config: dict, metrics: dict, created_at: str) -> dict:
    return {
        "schema_version": "railmind-experiment-run-v1",
        "experiment_id": experiment_id,
        "experiment_group": group,
        "name": name,
        "config": config,
        "metrics": metrics,
        "artifact_path": f"artifacts/experiments/{group}/{experiment_id}",
        "artifact_files": ["experiment_run.json"],
        "created_at": created_at,
        "status": "completed",
    }


def _write_experiment_artifacts(root: Path) -> None:
    e0 = root / "nlp" / "e0"
    e0.mkdir(parents=True)
    record = _record(
        "nlp-e0", "nlp", "E0",
        {"seed": 20261220, "model_version": "e0-char-tfidf-ovr-lr-v1", "environment": {"python": "3.11.18"}},
        {
            "sample_count": 379, "intent_macro_f1": 0.9224,
            "intent_exact_match_rate": 0.8179, "entity_strict_micro_f1": 0.8462,
            "latency": {"p95_ms": 4.5},
        },
        "2026-12-20T07:36:04+00:00",
    )
    (e0 / "experiment_run.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    case = {
        "sample_id": "test:demo:0", "split": "test",
        "utterance": "想去杭州西湖玩", "error_categories": ["slot_spurious_entity"],
        "gold_intent_labels": ["INFORM_CONSTRAINT"], "predicted_intent_labels": ["INFORM_CONSTRAINT", "REQUEST_TRAIN"],
        "gold_entities": [], "predicted_entities": [{"type": "DESTINATION", "start": 2, "end": 4, "text": "杭州"}],
    }
    (e0 / "error_cases.jsonl").write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")

    rag = root / "retrieval" / "r0-r3"
    rag.mkdir(parents=True)
    retrieval = {
        code: {"recall_at_5": round(0.95 + index * 0.005, 6), "mrr_at_5": round(0.91 + index * 0.02, 6),
               "required_full_hit": {"numerator": 23, "denominator": 24}}
        for index, code in enumerate(("R0", "R1", "R2", "R3"))
    }
    rag_record = _record(
        "rag-r0-r3", "rag", "R0~R3 铁路知识检索对照实验",
        {"experiment_schema_version": "railmind-rag-r0-r3-v1", "retrieval": {"rrf_k": 60},
         "environment": {"python": "3.11.18"}},
        {
            "question_count": 30,
            "splits": {"all": {"question_count": 30, "answerable_count": 24, "no_evidence_count": 6,
                               "retrieval": retrieval}},
            "latency_ms": {
                "R0": {"p95_ms": 0.5}, "R1": {"p95_ms": 30.5},
                "R2": {"p95_ms": 60.5}, "R3": {"p95_ms": 96.759},
            },
            "memory": {"cuda_peak_allocated_mb": 1265.0},
            "failures": {"behavior_mismatches": ["CF-04"]},
        },
        "2026-12-20T16:55:50+00:00",
    )
    (rag / "experiment_run.json").write_text(json.dumps(rag_record, ensure_ascii=False), encoding="utf-8")
    results = {
        "schema_version": "railmind-rag-r0-r3-v1",
        "question_results": [{
            "id": "CF-04", "question": "开车后改签的车票还能退票吗？",
            "category": "confusable_clause", "expected_status": "SUCCESS",
            "status": "NEEDS_INPUT", "expected_behavior": "answer", "behavior_match": False,
        }],
    }
    (rag / "results.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def _seed(database_url: str, index_dir: Path) -> None:
    upgrade_database(database_url)
    database = Database(Settings(_env_file=None, database_url=database_url))
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert summary.ok, summary
        with database.session() as session:
            seed_simulated_railway(
                session, start_date=date(2026, 12, 20), end_date=date(2026, 12, 27)
            )
        build_knowledge_index(database, index_dir, HashingEncoder())
    finally:
        database.dispose()


def _sse_events(api: httpx.Client, run_id: str) -> list[dict]:
    response = api.get(f"/api/runs/{run_id}/events")
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def _verify(base: str, artifacts_dir: Path, snapshot_before: dict[str, str]) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        page.set_default_timeout(15000)
        errors: list[str] = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        loc = page.locator
        label = page.get_by_label
        page.goto(f"{base}/", wait_until="networkidle")

        page.get_by_title("算法实验室", exact=True).click()
        expect(loc(".sx")).to_be_visible()
        expect(loc(".sx")).to_contain_text("尚未解析")
        button = lambda text: page.get_by_role("button", name=text, exact=True).first

        # 1. NLP 规则演示：真实区间与状态差异，明确不伪造置信度。
        button("从南京到杭州，几点出发，坐多久？").click()
        expect(loc(".sxMarked mark").first).to_be_visible()
        expect(loc(".sx")).to_contain_text("规则演示")
        expect(loc(".sx")).to_contain_text("未提供预测置信度")
        expect(loc(".sx")).to_contain_text("状态差异")
        expect(loc(".sxRow")).not_to_have_count(0)

        # 2. 正式对话知识问答，产生真实执行追踪与检索快照。
        page.get_by_title("智能出行", exact=True).click()
        composer = loc("textarea[aria-label='出行需求']")
        composer.fill("开车前48小时以上退票费怎么收？")
        label("发送消息").click()
        reply = loc(".thread .reply").last
        expect(reply).to_contain_text("根据官方资料", timeout=20000)
        expect(label("发送消息")).to_be_visible()

        with httpx.Client(base_url=base, timeout=15.0, trust_env=False) as api:
            conversations = api.get("/api/conversations").json()["items"]
            assert len(conversations) == 1
            conversation_id = conversations[0]["id"]
            trace = api.get(f"/api/lab/conversations/{conversation_id}/trace").json()
            assert trace["available"] is True
            run = trace["run"]
            assert run["status"] == "COMPLETED"
            tools = [task["tool"] for task in run["tasks"]]
            assert "search_railway_knowledge" in tools
            events = _sse_events(api, run["run_id"])
            assert [event["type"] for event in events if event["type"].startswith("run.")][-1] == "run.completed"
            tool_events = {
                event["payload"]["task_id"]: event
                for event in events
                if event["type"] in {"task.completed", "task.failed", "task.skipped", "task.cancelled"}
                and event["payload"].get("task_id") != "answer_generation"
            }
            for task in run["tasks"]:
                event = tool_events[task["task_id"]]
                expected_type = {
                    "COMPLETED": "task.completed", "FAILED": "task.failed",
                    "SKIPPED": "task.skipped", "CANCELLED": "task.cancelled",
                }[task["status"]]
                assert event["type"] == expected_type
                if "duration_ms" in event["payload"]:
                    assert event["payload"]["duration_ms"] == task["duration_ms"]
            retrieval = api.get(f"/api/lab/conversations/{conversation_id}/retrieval").json()
            assert retrieval["available"] is True
            analysis = retrieval["analysis"]
            assert analysis["status"] == "SUCCESS"
            assert analysis["evidence"]
            assert analysis["resolved_query"]
            assert analysis["degraded"] is True
            assert analysis["mode"] == "DEGRADED_RRF_FALLBACK"
            assert analysis["trace"]["bm25"]
            state = api.get(f"/api/conversations/{conversation_id}").json()["state"]
            assert run["run_id"] in state["focus"]["retrieval_analyses"]

        # 3. 对话追踪展示真实 DAG 与耗时/Token，并与同轮快照一致。
        page.get_by_title("算法实验室", exact=True).click()
        button("对话追踪").click()
        expect(loc(".sx")).to_contain_text("真实执行追踪")
        expect(loc(".sxFlow button").first).to_be_visible()
        expect(loc(".sxFlow")).to_contain_text("检索铁路知识")
        expect(loc(".sxFlow")).to_contain_text("依赖")
        expect(loc(".sx")).to_contain_text("总耗时")
        expect(loc(".sx")).to_contain_text("Token")
        loc(".sxFlow button").first.click()
        expect(loc("blockquote")).to_contain_text("任务 search_railway_knowledge")
        expect(loc("blockquote")).to_contain_text("状态")
        expect(loc("blockquote")).to_contain_text("耗时")

        # 4. 检索分析加载同轮真实快照（重排降级回退 RRF），再跑只读诊断无依据问题。
        button("检索分析").click()
        expect(loc(".sx")).to_contain_text("同轮会话快照")
        expect(loc(".sx")).to_contain_text("降级（重排失败，回退 RRF）")
        expect(loc(".sx")).to_contain_text("原问题")
        expect(loc(".sx")).to_contain_text("补全问题")
        expect(loc(".sx")).to_contain_text("BM25 排名")
        expect(loc(".sx")).to_contain_text("BGE 向量排名")
        expect(loc(".sx")).to_contain_text("RRF 融合排名")
        expect(loc(".sx")).to_contain_text("最终引用")
        expect(loc(".sx")).to_contain_text("售票窗口退票")
        label("测试文本").fill("量子纠缠火星旅行是什么？")
        loc(".sxLine .sxBlue").click()
        expect(loc(".sx")).to_contain_text("只读诊断检索")
        expect(loc(".sx")).to_contain_text("无依据（未生成引用）")
        expect(loc(".sx")).to_contain_text("未找到足够依据")
        expect(loc(".sx")).to_contain_text("无最终证据")

        # 5. 模型评估读取真实产物；缺失的 P0～P2 明确诊断，详情展示分母、配置与反例。
        button("模型评估").click()
        expect(loc(".sx")).to_contain_text("真实实验产物")
        expect(loc("tbody tr")).to_have_count(4)
        expect(loc("tbody")).to_contain_text("E0")
        expect(loc("tbody")).to_contain_text("0.9224")
        expect(loc("tbody")).to_contain_text("379")
        expect(loc("tbody")).to_contain_text("未找到实验产物")
        loc(".sxTabs button", has_text="知识检索").click()
        expect(loc("tbody")).to_contain_text("96.759 ms")
        expect(loc("tbody")).to_contain_text("23/24")
        loc(".sxTabs button", has_text="行程搜索").click()
        expect(loc("tbody tr")).to_have_count(3)
        expect(loc("tbody")).to_contain_text("未找到实验产物")
        expect(loc(".sx")).to_contain_text("未找到对应实验产物")
        loc(".sxTabs button", has_text="意图与槽位").click()
        loc("tbody tr").first.locator("button").click()
        expect(loc(".sx")).to_contain_text("样本分母")
        expect(loc(".sx")).to_contain_text("sample_count=379")
        expect(loc(".sx")).to_contain_text("版本配置")
        expect(loc(".sx")).to_contain_text("反例")
        expect(loc(".sx")).to_contain_text("想去杭州西湖玩")
        expect(loc(".sx")).to_contain_text("期望：")
        expect(loc(".sx")).to_contain_text("产物诊断")
        expect(loc(".sx")).to_contain_text("EXPECTED_ARTIFACT_NOT_FOUND")

        page.evaluate("document.fonts.ready")
        page.screenshot(path=OUT / "w11-lab-formal.png")
        assert not errors, errors
        browser.close()

    assert _snapshot(artifacts_dir) == snapshot_before
    with httpx.Client(base_url=base, timeout=5.0, trust_env=False) as api:
        assert len(api.get("/api/conversations").json()["items"]) == 1


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="railmind-w11-lab-") as temp_dir:
        tmp_path = Path(temp_dir)
        artifacts_dir = tmp_path / "experiments"
        _write_experiment_artifacts(artifacts_dir)
        snapshot_before = _snapshot(artifacts_dir)
        index_dir = tmp_path / "knowledge-index"
        with _mock_openai() as (mock_base_url, _state):
            with _running_service(
                tmp_path,
                mock_base_url,
                seed=lambda database_url: _seed(database_url, index_dir),
                knowledge_index_dir=index_dir,
                experiments_dir=artifacts_dir,
            ) as (base, _database_path, _log_path):
                _verify(base, artifacts_dir, snapshot_before)
        print("w11 lab OK: NLP preview, real trace, retrieval analysis, experiment artifacts")


if __name__ == "__main__":
    main()
