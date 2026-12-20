"""检索实验执行层：隔离临时库/索引、生产只读工具调用与预热后计时。"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.build_index import build_knowledge_index  # noqa: E402
from app.rag.importer import import_knowledge  # noqa: E402
from app.rag.index_store import LoadedIndex, load_index  # noqa: E402
from app.rag.schema import DEFAULT_SOURCE_DIR  # noqa: E402
from app.rag.tool_schemas import (  # noqa: E402
    SearchRailwayKnowledgeInput,
    SearchRailwayKnowledgeOutput,
)
from app.rag.tools import KnowledgeToolService  # noqa: E402

from experiments.retrieval.observability import reset_cuda_peak  # noqa: E402
from experiments.retrieval.questions import Question, QuestionSet  # noqa: E402


class RetrievalExperimentError(RuntimeError):
    """实验运行前置条件或单题检索结果不满足契约。"""


@dataclass(frozen=True)
class TimingSample:
    lexical_ms: float
    vector_ms: float
    fusion_ms: float
    rerank_ms: float
    expansion_ms: float
    total_ms: float

    def by_group(self) -> dict[str, float]:
        return {
            "R0": self.lexical_ms,
            "R1": self.vector_ms,
            "R2": round(self.lexical_ms + self.vector_ms + self.fusion_ms, 3),
            "R3": self.total_ms,
            "lexical_ms": self.lexical_ms,
            "vector_ms": self.vector_ms,
            "fusion_ms": self.fusion_ms,
            "rerank_ms": self.rerank_ms,
            "expansion_ms": self.expansion_ms,
            "total_ms": self.total_ms,
        }


def search_question(
    service: KnowledgeToolService,
    question: Question,
) -> SearchRailwayKnowledgeOutput:
    payload = SearchRailwayKnowledgeInput(
        original_query=question.question,
        resolved_query=question.resolved_query,
        conditions=question.conditions or None,
    )
    return service.search_railway_knowledge(payload)


def require_output(
    question: Question,
    output: SearchRailwayKnowledgeOutput,
) -> SearchRailwayKnowledgeOutput:
    if output.data is None:
        code = output.error.code if output.error is not None else None
        raise RetrievalExperimentError(
            f"题目 {question.id} 检索未返回数据：status={output.status.value} error={code}"
        )
    return output


def run_questions(
    question_set: QuestionSet,
    service: KnowledgeToolService,
    *,
    measure_timing: bool,
    timing_repeats: int,
) -> tuple[dict[str, SearchRailwayKnowledgeOutput], dict[str, list[float]]]:
    outputs: dict[str, SearchRailwayKnowledgeOutput] = {}
    samples: dict[str, list[float]] = {}
    if not measure_timing:
        for question in question_set.questions:
            outputs[question.id] = require_output(
                question, search_question(service, question)
            )
        return outputs, samples

    for question in question_set.questions:
        require_output(question, search_question(service, question))
    reset_cuda_peak()
    for question in question_set.questions:
        chosen: SearchRailwayKnowledgeOutput | None = None
        for _repeat in range(timing_repeats):
            output = require_output(question, search_question(service, question))
            chosen = output
            assert output.data is not None
            timings = output.data.timings_ms
            sample = TimingSample(
                lexical_ms=timings.lexical_ms,
                vector_ms=timings.vector_ms,
                fusion_ms=timings.fusion_ms,
                rerank_ms=timings.rerank_ms,
                expansion_ms=timings.expansion_ms,
                total_ms=timings.total_ms,
            )
            for key, value in sample.by_group().items():
                samples.setdefault(key, []).append(value)
        assert chosen is not None
        outputs[question.id] = chosen
    return outputs, samples


def build_isolated_service(
    *,
    encoder: Any,
    reranker: Any,
    clock: Callable[[], datetime],
    temp_dir: Path,
) -> tuple[KnowledgeToolService, LoadedIndex, int, int, Database]:
    database_url = f"sqlite:///{(temp_dir / 'eval.db').as_posix()}"
    index_dir = temp_dir / "index"
    settings = Settings(
        _env_file=None,
        database_url=database_url,
        knowledge_index_dir=index_dir,
    )
    upgrade_database(settings.database_url)
    database = Database(settings)
    try:
        summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
        if not summary.ok:
            raise RetrievalExperimentError("官方知识语料导入失败，无法运行检索实验")
        build = build_knowledge_index(database, index_dir, encoder)
        index = load_index(index_dir)
        service = KnowledgeToolService(
            database,
            index_dir=index_dir,
            encoder=encoder,
            reranker=reranker,
            clock=clock,
        )
        return service, index, build.documents, build.chunks, database
    except Exception:
        database.dispose()
        raise


__all__ = [
    "RetrievalExperimentError",
    "TimingSample",
    "build_isolated_service",
    "require_output",
    "run_questions",
    "search_question",
]
