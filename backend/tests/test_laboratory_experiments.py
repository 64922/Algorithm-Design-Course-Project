from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app

SCHEMA = "railmind-experiment-run-v1"


def _write_record(root: Path, relative: str, payload: dict[str, Any]) -> Path:
    directory = root / relative
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "experiment_run.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_lines(root: Path, relative: str, items: list[dict[str, Any]]) -> None:
    directory = root / relative
    directory.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(item, ensure_ascii=False) for item in items]
    (directory / "error_cases.jsonl").write_text(
        "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
    )


def _write_json(root: Path, relative: str, name: str, payload: Any) -> None:
    directory = root / relative
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _record(
    experiment_id: str,
    group: str,
    *,
    created_at: str,
    artifact_path: str,
    config: dict[str, Any],
    metrics: dict[str, Any],
    name: str = "实验",
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA,
        "experiment_id": experiment_id,
        "experiment_group": group,
        "name": name,
        "config": config,
        "metrics": metrics,
        "artifact_path": artifact_path,
        "artifact_files": ["experiment_run.json"],
        "created_at": created_at,
        "status": "completed",
    }


def _nlp_record(index: int, created_at: str) -> dict[str, Any]:
    return _record(
        f"nlp-e{index}",
        "nlp",
        created_at=created_at,
        artifact_path=f"artifacts/experiments/nlp/e{index}",
        name=f"E{index}",
        config={
            "seed": 20261220,
            "model_version": f"e{index}-model",
            "environment": {"python": "3.11.18"},
        },
        metrics={
            "sample_count": 379,
            "evaluated_sample_count": 379,
            "intent_eval_sample_count": 379,
            "intent_macro_f1": 0.9,
            "latency": {"p95_ms": 4.2},
        },
    )


def _rag_record() -> dict[str, Any]:
    return _record(
        "rag-r0-r3",
        "rag",
        created_at="2026-12-20T16:55:50+00:00",
        artifact_path="artifacts/experiments/retrieval/r0-r3",
        name="R0~R3",
        config={
            "experiment_schema_version": "railmind-rag-r0-r3-v1",
            "retrieval": {"rrf_k": 60, "hybrid_top_k": 10},
            "environment": {"python": "3.11.18"},
        },
        metrics={
            "question_count": 30,
            "splits": {
                "all": {
                    "question_count": 30,
                    "answerable_count": 24,
                    "no_evidence_count": 6,
                    "failures": {},
                }
            },
            "failures": {
                "behavior_mismatches": ["CF-04"],
                "no_evidence_false_accepts": ["NE-03", "NE-04"],
                "required_top5_misses": {"R0": ["CF-01"]},
            },
            "latency_ms": {"R3": {"p95_ms": 96.759}},
            "memory": {"cuda_peak_allocated_mb": 1265.0},
        },
    )


def _app(settings: Settings, root: Path) -> TestClient:
    settings = settings.model_copy(update={"experiments_dir": root})
    upgrade_database(settings.database_url)
    app = create_app(settings)
    return TestClient(app)


def test_list_experiments_missing_root_is_empty_and_diagnosable(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "missing-experiments"
    with _app(settings, root) as client:
        response = client.get("/api/experiments")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["items"] == []
    codes = {item["code"] for item in body["diagnostics"]}
    assert "ROOT_MISSING" in codes
    assert str(root) not in json.dumps(body, ensure_ascii=False)


def test_list_experiments_reads_valid_records_skips_corrupt_and_reports_missing(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "experiments"
    _write_record(root, "nlp/e0", _nlp_record(0, "2026-12-20T07:36:04+00:00"))
    _write_record(root, "nlp/e1", _nlp_record(1, "2026-12-20T11:15:03+00:00"))
    _write_record(root, "retrieval/r0-r3", _rag_record())
    broken = root / "nlp" / "e2"
    broken.mkdir(parents=True)
    (broken / "experiment_run.json").write_text("{broken json", encoding="utf-8")
    traversal = root / "nlp" / "e3"
    traversal.mkdir(parents=True)
    bad = _nlp_record(3, "2026-12-21T00:00:00+00:00")
    bad["artifact_path"] = "../outside"
    (traversal / "experiment_run.json").write_text(
        json.dumps(bad, ensure_ascii=False), encoding="utf-8"
    )
    with _app(settings, root) as client:
        response = client.get("/api/experiments")
    assert response.status_code == 200, response.text
    body = response.json()
    ids = [item["experiment_id"] for item in body["items"]]
    assert ids == ["rag-r0-r3", "nlp-e1", "nlp-e0"]
    assert len(ids) == len(set(ids))
    e1 = body["items"][1]
    assert e1["version"] == "e1-model"
    assert e1["seed"] == 20261220
    assert e1["sample_count"] == 379
    assert e1["denominators"]["sample_count"] == 379
    assert e1["config"]["model_version"] == "e1-model"
    assert e1["metrics"]["intent_macro_f1"] == 0.9
    assert e1["resources"]["latency"] == {"p95_ms": 4.2}
    rag = body["items"][0]
    assert rag["sample_count"] == 30
    assert rag["denominators"] == {
        "question_count": 30,
        "answerable_count": 24,
        "no_evidence_count": 6,
    }
    assert rag["resources"]["memory"] == {"cuda_peak_allocated_mb": 1265.0}
    diagnostics = body["diagnostics"]
    assert {item["code"] for item in diagnostics} == {
        "INVALID_ARTIFACT",
        "EXPECTED_ARTIFACT_NOT_FOUND",
    }
    invalid_paths = {item["path"] for item in diagnostics if item["code"] == "INVALID_ARTIFACT"}
    assert invalid_paths == {
        "nlp/e2/experiment_run.json",
        "nlp/e3/experiment_run.json",
    }
    missing = {
        item["experiment_id"]
        for item in diagnostics
        if item["code"] == "EXPECTED_ARTIFACT_NOT_FOUND"
    }
    assert {"nlp-e2", "nlp-e3", "planning-p0", "planning-p1", "planning-p2"} <= missing
    serialized = json.dumps(body, ensure_ascii=False)
    assert str(root) not in serialized
    assert str(tmp_path) not in serialized


def test_experiment_detail_exposes_counterexamples_with_pagination(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "experiments"
    _write_record(root, "nlp/e0", _nlp_record(0, "2026-12-20T07:36:04+00:00"))
    error_cases = [
        {
            "sample_id": f"test:{index}",
            "split": "test",
            "utterance": "想" * 300,
            "error_categories": ["slot_spurious_entity"],
            "error_details": [{"kind": "slot_spurious_entity"}],
            "gold_intent_labels": ["INFORM_CONSTRAINT"],
            "predicted_intent_labels": ["INFORM_CONSTRAINT", "REQUEST_TRAIN"],
            "gold_entities": [],
            "predicted_entities": [
                {"type": "DESTINATION", "start": 0, "end": 1, "text": "沪"}
            ],
        }
        for index in range(3)
    ]
    _write_lines(root, "nlp/e0", error_cases)
    _write_record(root, "retrieval/r0-r3", _rag_record())
    _write_json(
        root,
        "retrieval/r0-r3",
        "results.json",
        {
            "schema_version": "railmind-rag-r0-r3-v1",
            "question_results": [
                {
                    "id": "CF-04",
                    "question": "开车后改签的车票还能退票吗？",
                    "category": "confusable_clause",
                    "expected_status": "SUCCESS",
                    "status": "NEEDS_INPUT",
                    "expected_behavior": "answer",
                    "behavior_match": False,
                },
                {"id": "NE-03", "question": "护照遗失如何补办？"},
                {"id": "NE-04", "question": "精神损失赔偿标准？"},
            ],
        },
    )
    with _app(settings, root) as client:
        e0 = client.get("/api/experiments/nlp-e0?limit=2&offset=1")
        assert e0.status_code == 200, e0.text
        detail = e0.json()
        assert detail["experiment_id"] == "nlp-e0"
        cases = detail["counterexamples"]
        assert cases["total"] == 3
        assert cases["limit"] == 2
        assert cases["offset"] == 1
        assert cases["available"] is True
        assert cases["source"] == "error_cases.jsonl"
        assert [item["id"] for item in cases["items"]] == ["test:1", "test:2"]
        first = cases["items"][0]
        assert first["kind"] == "NLP_ERROR"
        assert len(first["input"] or "") <= 240
        assert "INFORM_CONSTRAINT" in (first["expected"] or "")
        assert "REQUEST_TRAIN" in (first["predicted"] or "")
        assert str(root) not in json.dumps(detail, ensure_ascii=False)

        rag_detail = client.get("/api/experiments/rag-r0-r3")
        assert rag_detail.status_code == 200, rag_detail.text
        rag_cases = rag_detail.json()["counterexamples"]
        assert rag_cases["available"] is True
        assert rag_cases["source"] == "metrics.failures"
        assert rag_cases["total"] == 4
        titles = [item["title"] for item in rag_cases["items"]]
        assert "无依据题被错误接受" in titles
        mismatch = next(item for item in rag_cases["items"] if item["id"] == "CF-04")
        assert mismatch["input"] == "开车后改签的车票还能退票吗？"
        assert "NEEDS_INPUT" in (mismatch["predicted"] or "")

        bad_limit = client.get("/api/experiments/nlp-e0?limit=0")
        assert bad_limit.status_code == 422
        missing = client.get("/api/experiments/not-exist")
        assert missing.status_code == 404
        corrupt = client.get("/api/experiments/nlp-e1")
        assert corrupt.status_code == 404


def test_experiments_handle_corrupt_ids_and_denominators(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "experiments"
    corrupt = _nlp_record(2, "2026-12-21T00:00:00+00:00")
    corrupt["metrics"] = ["not", "object"]
    _write_record(root, "nlp/e2", corrupt)
    rag = _rag_record()
    rag["metrics"].pop("splits")
    _write_record(root, "retrieval/r0-r3", rag)
    with _app(settings, root) as client:
        listing = client.get("/api/experiments").json()
        assert [item["experiment_id"] for item in listing["items"]] == ["rag-r0-r3"]
        assert listing["items"][0]["denominators"] == {"question_count": 30}
        codes = {item["code"]: item for item in listing["diagnostics"]}
        assert codes["INVALID_ARTIFACT"]["path"] == "nlp/e2/experiment_run.json"
        assert "EXPECTED_ARTIFACT_NOT_FOUND" in codes
        corrupt = client.get("/api/experiments/nlp-e2")
        assert corrupt.status_code == 422
        assert corrupt.json()["error"]["message"]


def test_experiments_reads_are_read_only(settings: Settings, tmp_path: Path) -> None:
    root = tmp_path / "experiments"
    _write_record(root, "nlp/e0", _nlp_record(0, "2026-12-20T07:36:04+00:00"))
    _write_lines(root, "nlp/e0", [])
    before = {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }
    with _app(settings, root) as client:
        assert client.get("/api/experiments").status_code == 200
        assert client.get("/api/experiments/nlp-e0").status_code == 200
    after = {
        str(path.relative_to(root)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_experiments_sanitize_embedded_windows_and_unc_absolute_paths(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "experiments"
    record = _nlp_record(0, "2026-12-20T07:36:04+00:00")
    record["config"]["environment"] = {
        "python": r"解释器 C:\Users\demo\envs\python.exe 已加载",
        "cache": [r"模型缓存 D:\models\e1\weights.bin", r"共享 \\fileserver\share\runs\e0"],
        "source_url": "https://kyfw.12306.cn/otn/gonggao/windowRefund.html",
        "artifact_hint": "artifacts/experiments/nlp/e0",
    }
    record["metrics"]["latency"] = {
        "p95_ms": 4.2,
        "detail": "P95 4.2 ms（采样 C:/models/e1/trace.jsonl）",
    }
    record["metrics"]["memory"] = {"note": "加载失败：\\\\nas\\share\\blob"}
    _write_record(root, "nlp/e0", record)
    with _app(settings, root) as client:
        response = client.get("/api/experiments")
        detail = client.get("/api/experiments/nlp-e0")
    assert response.status_code == 200, response.text
    assert detail.status_code == 200, detail.text
    body = response.json()
    item = body["items"][0]
    environment = item["config"]["environment"]
    assert environment["python"] == "解释器 [绝对路径已隐藏] 已加载"
    assert environment["cache"] == [
        "模型缓存 [绝对路径已隐藏]",
        "共享 [绝对路径已隐藏]",
    ]
    assert environment["source_url"] == (
        "https://kyfw.12306.cn/otn/gonggao/windowRefund.html"
    )
    assert environment["artifact_hint"] == "artifacts/experiments/nlp/e0"
    assert item["metrics"]["latency"]["p95_ms"] == 4.2
    assert item["metrics"]["latency"]["detail"] == "P95 4.2 ms（采样 [绝对路径已隐藏]）"
    assert item["metrics"]["memory"]["note"] == "加载失败：[绝对路径已隐藏]"
    serialized = json.dumps(body, ensure_ascii=False)
    for leaked in (
        "C:", "D:", "C:/", "\\\\fileserver", "\\\\nas", "demo",
        "weights.bin", "trace.jsonl", "share", "blob",
    ):
        assert leaked not in serialized
