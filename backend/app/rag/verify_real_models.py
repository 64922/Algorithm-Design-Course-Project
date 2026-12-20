"""真实本地 BGE 模型单独验证入口（不参与默认离线测试，不联网、不提交权重）。

在临时 SQLite 中导入固定官方语料、构建临时索引并运行若干固定问题：

    python -m app.rag.verify_real_models \
        --embedding-model-dir <bge-small-zh-v1.5 本地目录> \
        --reranker-model-dir <bge-reranker-base 本地目录>
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pydantic import ValidationError  # noqa: E402

from app.core.config import Settings, format_config_error  # noqa: E402
from app.database.migrate import upgrade_database  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.build_index import build_knowledge_index  # noqa: E402
from app.rag.errors import KnowledgeIndexError  # noqa: E402
from app.rag.importer import import_knowledge  # noqa: E402
from app.rag.model_runtime import BgeEncoder, BgeReranker  # noqa: E402
from app.rag.schema import DEFAULT_SOURCE_DIR  # noqa: E402
from app.rag.tool_schemas import (  # noqa: E402
    GetKnowledgeSourceInput,
    SearchRailwayKnowledgeInput,
)
from app.rag.tools import KnowledgeToolService  # noqa: E402

_QUERIES: tuple[SearchRailwayKnowledgeInput, ...] = (
    SearchRailwayKnowledgeInput(
        original_query="退票费怎么收？", resolved_query="退票费怎么收"
    ),
    SearchRailwayKnowledgeInput(
        original_query="学生票怎么买？", resolved_query="学生优惠票怎么买"
    ),
    SearchRailwayKnowledgeInput(
        original_query="那毕业生呢", resolved_query="毕业生如何购买学生优惠票"
    ),
    SearchRailwayKnowledgeInput(
        original_query="列车已经开了还能退票吗",
        resolved_query="列车已经开了还能退票吗",
    ),
    SearchRailwayKnowledgeInput(
        original_query="列车已经开了还能退票吗",
        resolved_query="列车晚点导致未乘车怎么退票",
        conditions={"refund_reason": "列车晚点"},
    ),
    SearchRailwayKnowledgeInput(
        original_query="哪些情况不办理退票？",
        resolved_query="哪些情况不办理退票",
    ),
    SearchRailwayKnowledgeInput(
        original_query="开车前48小时以上改签费怎么收？",
        resolved_query="开车前48小时以上改签费怎么收",
    ),
    SearchRailwayKnowledgeInput(
        original_query="可以带多少香烟？", resolved_query="可以带多少香烟"
    ),
    SearchRailwayKnowledgeInput(
        original_query="量子纠缠火星旅行是什么？", resolved_query="量子纠缠火星旅行是什么"
    ),
)


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def _memory_summary() -> str:
    try:
        import torch

        if bool(torch.cuda.is_available()):
            peak = torch.cuda.max_memory_allocated() / 1024.0 / 1024.0
            reserved = torch.cuda.max_memory_reserved() / 1024.0 / 1024.0
            return f"cuda_peak_allocated_mb={peak:.1f} cuda_peak_reserved_mb={reserved:.1f}"
    except Exception:
        return "memory_unknown"
    return "cpu"


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(description="真实 BGE 混合检索与重排单独验证")
    parser.add_argument("--embedding-model-dir", type=Path, default=None)
    parser.add_argument("--reranker-model-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        overrides: dict[str, object] = {}
        if args.embedding_model_dir:
            overrides["knowledge_embedding_model_dir"] = args.embedding_model_dir
        if args.reranker_model_dir:
            overrides["knowledge_reranker_model_dir"] = args.reranker_model_dir
        settings = Settings(_env_file=None, **overrides)  # type: ignore[arg-type]
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="railmind-rag-verify-") as directory:
        temp_root = Path(directory)
        settings = settings.model_copy(
            update={
                "database_url": f"sqlite:///{(temp_root / 'verify.db').as_posix()}",
                "knowledge_index_dir": temp_root / "index",
            }
        )
        upgrade_database(settings.database_url)
        database = Database(settings)
        try:
            summary = import_knowledge(DEFAULT_SOURCE_DIR, database)
            if not summary.ok:
                print("知识导入失败", file=sys.stderr)
                return 1
            encoder = BgeEncoder(settings.knowledge_embedding_model_dir)
            reranker = BgeReranker(settings.knowledge_reranker_model_dir)
            started = time.perf_counter()
            try:
                build = build_knowledge_index(
                    database, settings.knowledge_index_dir, encoder
                )
            except KnowledgeIndexError as error:
                print(f"索引构建失败：{error}", file=sys.stderr)
                return 1
            build_seconds = time.perf_counter() - started
            print(
                f"INDEX status={build.status} generation={build.generation} "
                f"documents={build.documents} chunks={build.chunks} "
                f"dimension={build.dimension} build_seconds={build_seconds:.3f} "
                f"encoder_device={encoder.device} encoder_degraded={encoder.degraded_reason}"
            )
            service = KnowledgeToolService(
                database,
                index_dir=settings.knowledge_index_dir,
                encoder=encoder,
                reranker=reranker,
            )
            for index, query in enumerate(_QUERIES, start=1):
                result = service.search_railway_knowledge(query)
                data = result.data
                print(
                    f"\n[{index}] original={query.original_query!r} "
                    f"resolved={query.resolved_query!r}"
                )
                error_code = result.error.code if result.error else None
                print(
                    f"status={result.status.value} degraded={result.degraded} "
                    f"missing_fields={result.missing_fields} error={error_code}"
                )
                if data is None:
                    continue
                print(
                    f"sufficiency={data.sufficiency.level} "
                    f"conflicts={len(data.sufficiency.conflicts)} "
                    f"total_ms={data.timings_ms.total_ms:.3f} "
                    f"lexical_ms={data.timings_ms.lexical_ms:.3f} "
                    f"vector_ms={data.timings_ms.vector_ms:.3f} "
                    f"rerank_ms={data.timings_ms.rerank_ms:.3f} "
                    f"degraded_reasons={data.degraded_reasons}"
                )
                print(
                    f"routes bm25={len(data.trace.bm25)} vector={len(data.trace.vector)} "
                    f"rrf={len(data.trace.rrf)} reranked={data.trace.reranked}"
                )
                for item in data.items:
                    preview = item.content.replace("\n", " ")[:70]
                    print(
                        f"  #{item.rank} [{item.rank_source}] id={item.chunk_id} "
                        f"v={item.version} loc={item.location} score={item.rerank_score} "
                        f"src={item.source_url} | {preview}"
                    )
                if result.status.value in ("SUCCESS", "NEEDS_INPUT") and data.items:
                    first = data.items[0]
                    source_result = service.get_knowledge_source(
                        GetKnowledgeSourceInput(
                            chunk_id=first.chunk_id, version=first.version
                        )
                    )
                    source_data = source_result.data
                    print(
                        f"source status={source_result.status.value} "
                        f"related={len(source_data.related_clauses) if source_data else 0} "
                        f"elapsed_ms={source_data.elapsed_ms if source_data else None}"
                    )
            print(
                f"\nDEVICES encoder={encoder.device} encoder_degraded={encoder.degraded_reason} "
                f"reranker={reranker.device} reranker_degraded={reranker.degraded_reason}"
            )
            print(f"MEMORY {_memory_summary()}")
        finally:
            database.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
