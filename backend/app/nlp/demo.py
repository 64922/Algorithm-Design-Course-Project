"""离线固定样例 CLI：验证 E1 冻结产物 + 规则 + 业务语义解析（不调用 DeepSeek）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.config import DEFAULT_NLP_MODEL_DIR
from app.nlp.local_model import E1LocalNluPredictor
from app.nlp.service import SemanticService

FIXED_SAMPLES: tuple[str, ...] = (
    "二等座多少钱",
    "明天从汉口到上海虹桥，两个人，二等座，每人一千五",
    "帮我规划两个人往返上海的行程，两个人一共一千五",
    "明天从武汉到上海的高铁票有哪些",
    "如果退了小王的返程票要扣多少",
    "申请改签小王的返程",
    "申请退票小王的去程",
    "确认，就按这个办",
    "第一套去程配第三套返程，能带自行车吗",
    "从武汉到武汉，明天的车票",
)


def _resolve_model_dir(value: str | None) -> Path:
    if value:
        return Path(value)
    env_value = os.environ.get("RAILMIND_NLP_MODEL_DIR")
    if env_value:
        return Path(env_value)
    return DEFAULT_NLP_MODEL_DIR


def _summarize(result: Any) -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    for update in result.normalized_fields:
        value = update.value
        serialized = value.model_dump(mode="json") if hasattr(value, "model_dump") else value
        fields.append({
            "field": update.field,
            "op": update.op,
            "value": serialized,
            "raw_text": update.raw_text,
            "start": update.start,
            "end": update.end,
            "source": update.source,
            "target": update.target.model_dump(mode="json"),
            "revision": update.revision,
            "proposed_by": update.proposed_by,
        })
    return {
        "raw_text": result.raw_text,
        "business_intents": [item.value for item in result.business_intents],
        "rule_confidence": result.rule_confidence,
        "requested_attributes": list(result.requested_attributes),
        "supervisor": {
            "labels": [item.value for item in result.supervisor.labels],
            "probabilities": {
                key: round(value, 4)
                for key, value in sorted(result.supervisor.probabilities.items())
            },
            "entities": [
                item.model_dump(mode="json") for item in result.supervisor.entities
            ],
        },
        "local_model": result.local_model.model_dump(mode="json"),
        "normalized_fields": fields,
        "missing_fields": list(result.missing_fields),
        "next_question_fields": list(result.next_question_fields),
        "clarification_fields": list(result.clarification_fields),
        "conflicts": [item.model_dump(mode="json") for item in result.conflicts],
        "applied": result.applied,
        "authorized": result.authorized,
        "requires_backend_validation": result.requires_backend_validation,
        "degraded": result.degraded,
        "degraded_reasons": list(result.degraded_reasons),
        "assistant": result.assistant.model_dump(mode="json"),
    }


async def _run(model_dir: Path, samples: list[str], session_time: datetime) -> dict[str, Any]:
    service = SemanticService(local_predictor=E1LocalNluPredictor(model_dir))
    started = time.perf_counter()
    results = []
    for text in samples:
        result = await service.parse(text, session_time=session_time, revision=1)
        results.append(_summarize(result))
    total_ms = round((time.perf_counter() - started) * 1000.0, 3)
    return {
        "model_dir": str(model_dir),
        "session_time": session_time.isoformat(),
        "timezone": "Asia/Shanghai",
        "sample_count": len(samples),
        "total_ms": total_ms,
        "assistant_called": False,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RailMind 离线业务语义解析固定样例")
    parser.add_argument(
        "--model-dir",
        default=None,
        help="E1 模型产物目录（默认为 artifacts/models/nlp，允许 e1/ 子目录）",
    )
    parser.add_argument(
        "--session-time",
        default="2026-12-20T10:00:00+08:00",
        help="会话时间戳（ISO 8601，默认固定为 2026-12-20T10:00:00+08:00）",
    )
    parser.add_argument(
        "--sample",
        action="append",
        default=None,
        help="自定义样例，可重复；省略时运行内置固定样例",
    )
    parser.add_argument("--json", action="store_true", help="仅输出完整 JSON（默认即 JSON）")
    args = parser.parse_args(argv)
    del args.json
    model_dir = _resolve_model_dir(args.model_dir)
    samples = list(args.sample) if args.sample else list(FIXED_SAMPLES)
    session_time = datetime.fromisoformat(args.session_time)
    payload = asyncio.run(_run(model_dir, samples, session_time))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
