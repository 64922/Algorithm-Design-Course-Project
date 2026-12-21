"""实验反例只读读取：复用统一产物目录，限制大小与分页，不暴露绝对路径。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.laboratory.schemas import CounterexampleItem, CounterexamplePage

_RAG_FAILURE_TITLES = {
    "behavior_mismatches": "预期行为不匹配",
    "citation_failures": "引用回读失败",
    "expansion_misses": "关联扩展未命中",
    "no_evidence_false_accepts": "无依据题被错误接受",
    "required_top3_misses": "生成前三条必要证据未全命中",
    "required_top5_misses": "前五必要证据未全命中",
    "rerank_regressions": "重排退化",
}
_MAX_EXCERPT = 240
_MAX_SUMMARY = 400
_MAX_CASES = 5000


def _safe_child(root: Path, path: Path) -> Path | None:
    try:
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return resolved

def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _entities_text(value: Any) -> str:
    if not isinstance(value, list):
        return "无"
    rows: list[str] = []
    for item in value[:8]:
        if not isinstance(item, dict):
            continue
        rows.append(
            f"{item.get('type')}[{item.get('start')}:{item.get('end')}]={item.get('text')}"
        )
    return "，".join(rows) if rows else "无"


def _labels_text(value: Any) -> str:
    if not isinstance(value, list):
        return "无"
    labels = [str(item) for item in value if isinstance(item, str)]
    return "、".join(labels) if labels else "无"


def _nlp_case(item: dict[str, Any]) -> CounterexampleItem:
    categories = item.get("error_categories")
    category_text = (
        "、".join(str(entry) for entry in categories if isinstance(entry, str))
        if isinstance(categories, list)
        else ""
    )
    expected = (
        f"意图 {_labels_text(item.get('gold_intent_labels'))}；"
        f"实体 {_entities_text(item.get('gold_entities'))}"
    )
    predicted = (
        f"意图 {_labels_text(item.get('predicted_intent_labels'))}；"
        f"实体 {_entities_text(item.get('predicted_entities'))}"
    )
    sample_id = item.get("sample_id")
    utterance = item.get("utterance")
    return CounterexampleItem(
        kind="NLP_ERROR",
        id=str(sample_id) if isinstance(sample_id, (str, int)) else None,
        title=_clip(category_text, 120) or "解析错误",
        input=_clip(utterance if isinstance(utterance, str) else None, _MAX_EXCERPT),
        expected=_clip(expected, _MAX_SUMMARY),
        predicted=_clip(predicted, _MAX_SUMMARY),
        note=item.get("split") if isinstance(item.get("split"), str) else None,
    )


def _read_error_cases(directory: Path, root: Path) -> list[CounterexampleItem] | None:
    path = _safe_child(root, directory / "error_cases.jsonl")
    if path is None or not path.is_file():
        return None
    items: list[CounterexampleItem] = []
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if len(items) >= _MAX_CASES:
                    break
                text = line.strip()
                if not text:
                    continue
                try:
                    raw = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(raw, dict):
                    items.append(_nlp_case(raw))
    except (OSError, UnicodeError):
        return None
    return items


def _rag_failure_entries(metrics: dict[str, Any]) -> list[tuple[str, str]]:
    failures = metrics.get("failures")
    if not isinstance(failures, dict):
        return []
    entries: list[tuple[str, str]] = []
    for key, value in failures.items():
        if key.endswith("_improvements"):
            continue
        title = _RAG_FAILURE_TITLES.get(key, key) or key
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    entries.append((item, title))
                elif isinstance(item, dict) and isinstance(item.get("id"), str):
                    entries.append((str(item["id"]), title))
        elif isinstance(value, dict):
            for group, group_items in value.items():
                if isinstance(group_items, list):
                    for item in group_items:
                        if isinstance(item, str):
                            entries.append((item, f"{title}（{group}）"))
    return entries


def _read_rag_failures(
    record: dict[str, Any], path: Path, root: Path
) -> list[CounterexampleItem] | None:
    metrics = record["metrics"]
    if not isinstance(metrics.get("failures"), dict):
        return None
    entries = _rag_failure_entries(metrics)
    questions: dict[str, dict[str, Any]] = {}
    candidate = _safe_child(root, path.parent / "results.json")
    if candidate is not None and candidate.is_file():
        try:
            results = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            results = None
        rows = results.get("question_results") if isinstance(results, dict) else None
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("id"), str):
                    questions[row["id"]] = row
    items: list[CounterexampleItem] = []
    for question_id, title in entries[:_MAX_CASES]:
        row = questions.get(question_id, {})
        expected = " / ".join(
            str(row[key])
            for key in ("expected_status", "expected_behavior")
            if row.get(key) is not None
        )
        predicted = " / ".join(
            str(row[key]) for key in ("status", "error_code") if row.get(key) is not None
        )
        if row.get("behavior_match") is False:
            predicted = (predicted + " / 行为不匹配").strip(" /")
        items.append(
            CounterexampleItem(
                kind="RAG_FAILURE",
                id=question_id,
                title=title,
                input=_clip(
                    row.get("question") if isinstance(row.get("question"), str) else None,
                    _MAX_EXCERPT,
                ),
                expected=_clip(expected or None, _MAX_SUMMARY),
                predicted=_clip(predicted or None, _MAX_SUMMARY),
                note=row.get("category") if isinstance(row.get("category"), str) else None,
            )
        )
    return items


def build_counterexample_page(
    record: dict[str, Any], path: Path, root: Path, *, limit: int, offset: int
) -> CounterexamplePage:
    directory = path.parent
    items: list[CounterexampleItem] | None = None
    source: str | None = None
    group = str(record["experiment_group"]).strip().lower()
    if group == "rag":
        items = _read_rag_failures(record, path, root)
        if items is not None:
            source = "metrics.failures"
    if items is None:
        items = _read_error_cases(directory, root)
        if items is not None:
            source = "error_cases.jsonl"
    if items is None:
        return CounterexamplePage(
            items=[],
            total=0,
            limit=limit,
            offset=offset,
            source=None,
            available=False,
            reason="NO_COUNTEREXAMPLE_SOURCE",
        )
    total = len(items)
    return CounterexamplePage(
        items=items[offset : offset + limit],
        total=total,
        limit=limit,
        offset=offset,
        source=source,
        available=True,
        reason=None,
    )

