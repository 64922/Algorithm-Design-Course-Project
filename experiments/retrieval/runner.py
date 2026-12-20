"""R0～R3 铁路知识检索对照实验入口：复用生产检索流水线与只读知识工具。"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experiments.retrieval.artifacts import (  # noqa: E402
    RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
)
from experiments.retrieval.configuration import build_config  # noqa: E402
from experiments.retrieval.execution import (  # noqa: E402
    RetrievalExperimentError,
    build_isolated_service,
    run_questions,
)
from experiments.retrieval.metrics import aggregate_metrics, summarize_latency  # noqa: E402
from experiments.retrieval.observability import (  # noqa: E402
    collect_environment,
    memory_summary,
    model_summary,
)
from experiments.retrieval.payloads import question_payload  # noqa: E402
from experiments.retrieval.questions import DEFAULT_QUESTIONS_PATH, QuestionSet  # noqa: E402


def run_retrieval_experiment(
    question_set: QuestionSet,
    *,
    encoder: Any,
    reranker: Any,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    measure_timing: bool = True,
    timing_repeats: int = 3,
    questions_path: Path = DEFAULT_QUESTIONS_PATH,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在隔离临时 SQLite/索引上运行固定 30 题 R0～R3 实验并返回配置、指标与结果。"""

    if timing_repeats < 1:
        raise RetrievalExperimentError("timing_repeats 必须大于等于 1")
    with tempfile.TemporaryDirectory(prefix="railmind-rag-eval-") as directory:
        temp_dir = Path(directory)
        service, index, build_documents, build_chunks, database = build_isolated_service(
            encoder=encoder,
            reranker=reranker,
            clock=clock,
            temp_dir=temp_dir,
        )
        try:
            outputs, samples = run_questions(
                question_set,
                service,
                measure_timing=measure_timing,
                timing_repeats=timing_repeats,
            )
            question_results = [
                question_payload(
                    question,
                    outputs[question.id],
                    index=index,
                    service=service,
                    measure_timing=measure_timing,
                )
                for question in question_set.questions
            ]
            latency = summarize_latency(samples) if measure_timing else None
            memory = memory_summary(measure_timing)
            models = model_summary(encoder, reranker)
            config = build_config(
                question_set=question_set,
                questions_path=questions_path,
                index=index,
                build_documents=build_documents,
                build_chunks=build_chunks,
                measure_timing=measure_timing,
                timing_repeats=timing_repeats,
                environment=(
                    environment if environment is not None else collect_environment()
                ),
            )
            metrics = aggregate_metrics(
                question_results,
                latency=latency,
                memory=memory,
                models=models,
            )
            results = {
                "schema_version": RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
                "question_results": question_results,
            }
            return {"config": config, "metrics": metrics, "results": results}
        finally:
            database.dispose()


__all__ = [
    "RetrievalExperimentError",
    "collect_environment",
    "run_retrieval_experiment",
]
