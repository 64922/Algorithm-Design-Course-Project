"""实验配置载荷：固定语料版本、检索参数、题集划分与隔离协议。"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.rag.bm25 import BM25_B, BM25_K1  # noqa: E402
from app.rag.fusion import RRF_K  # noqa: E402
from app.rag.index_store import LoadedIndex  # noqa: E402
from app.rag.retrieval import (  # noqa: E402
    DEFAULT_MIN_VECTOR_SIMILARITY,
    FINAL_BASE_COUNT,
    HYBRID_TOP_K,
    MAX_EXPANSIONS,
    RERANK_CANDIDATES,
)
from app.rag.tokenization import TOKENIZER_VERSION  # noqa: E402

from experiments.retrieval.artifacts import (  # noqa: E402
    RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
)
from experiments.retrieval.metrics import BASE_TOP_K, RETRIEVAL_TOP_K  # noqa: E402
from experiments.retrieval.questions import CATEGORIES, SPLITS, QuestionSet  # noqa: E402


def _questions_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _question_file_label(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return Path(path).name


def build_config(
    *,
    question_set: QuestionSet,
    questions_path: Path,
    index: LoadedIndex,
    build_documents: int,
    build_chunks: int,
    measure_timing: bool,
    timing_repeats: int,
    environment: dict[str, Any],
) -> dict[str, Any]:
    split_payload: dict[str, Any] = {}
    for split in SPLITS:
        items = [item for item in question_set.questions if item.split == split]
        split_payload[split] = {
            "total": len(items),
            "categories": {
                category: sum(1 for item in items if item.category == category)
                for category in CATEGORIES
            },
        }
    return {
        "experiment_schema_version": RETRIEVAL_EXPERIMENT_SCHEMA_VERSION,
        "questions": {
            "file": _question_file_label(questions_path),
            "sha256": _questions_sha256(questions_path),
            "total": len(question_set.questions),
            "categories": {
                category: sum(
                    1 for item in question_set.questions if item.category == category
                )
                for category in CATEGORIES
            },
            "splits": split_payload,
            "evidence_ref_format": (
                "document_key+version+chunk_key+location -> official chunk_id"
            ),
        },
        "corpus": {
            "source": "data/knowledge",
            "documents": build_documents,
            "chunks": build_chunks,
            "corpus_fingerprint": index.manifest.corpus_fingerprint,
            "index_generation": index.generation,
            "index_format_version": index.manifest.index_format_version,
            "tokenizer_version": TOKENIZER_VERSION,
            "embedding_model": index.manifest.embedding.model,
            "query_instruction_version": index.manifest.embedding.query_instruction_version,
        },
        "retrieval": {
            "hybrid_top_k": HYBRID_TOP_K,
            "rerank_candidates": RERANK_CANDIDATES,
            "final_base_count": FINAL_BASE_COUNT,
            "max_expansions": MAX_EXPANSIONS,
            "rrf_k": RRF_K,
            "bm25_k1": BM25_K1,
            "bm25_b": BM25_B,
            "min_vector_similarity": DEFAULT_MIN_VECTOR_SIMILARITY,
            "groups": {
                "R0": "BM25",
                "R1": "BGE 向量精确检索",
                "R2": "R0 与 R1 经 RRF 融合",
                "R3": "R2 前 6 条经 BGE-reranker-base 重排",
            },
        },
        "scoring": {
            "retrieval_top_k": RETRIEVAL_TOP_K,
            "base_top_k": BASE_TOP_K,
            "dedupe_by": "chunk_id",
            "scored_before_expansion": True,
            "metrics": [
                "Recall@5",
                "MRR@5",
                "required_full_hit",
                "no_evidence_refusal",
                "generation_top3_required_full_hit",
                "related_expansion_expected_hit",
                "citation_verification",
            ],
            "definitions": {
                "recall_at_5": (
                    "前5去重结果命中可接受证据数 / 可接受证据总数，按有答案题宏平均"
                ),
                "mrr_at_5": "前5内首个可接受证据名次倒数，未命中计0，按有答案题宏平均",
                "required_full_hit": (
                    "每个必要证据组至少命中1条（组内为可接受替代）的题数/有答案题数"
                ),
                "no_evidence_refusal": (
                    "无依据题中生产检索返回 NO_RESULT、SUFFICIENCY=NONE、空证据"
                    "且有官方查询入口的题数/无依据题数"
                ),
                "generation_top3": (
                    "R3 生产结果中非扩展的基础前三条是否覆盖全部必要证据组"
                ),
                "related_expansion": (
                    "声明 expected_expansion_groups 的题中扩展证据是否补齐预期组"
                ),
            },
        },
        "protocol": {
            "splits": split_payload,
            "isolation": (
                "题集按 calibration/final 在每类各 3 题固定划分；调参只允许使用 "
                "calibration，final 不参与任何超参数、阈值或规则选择，结果单独报告；"
                "本次实验固定 W05 起点参数，未在题集上调整生产参数或规则。"
            ),
            "fixed_parameters": True,
            "training": False,
            "network_calls": 0,
            "generation_calls": 0,
            "completion": "每题固定 resolved_query、history 与 conditions；不动态补全",
        },
        "environment": environment,
        "timing": {
            "measure_timing": measure_timing,
            "repeats": timing_repeats,
            "scope": (
                "预热后重复运行生产检索流水线，取 timings_ms；R0=lexical_ms，"
                "R1=vector_ms，R2=lexical+vector+fusion，R3=total_ms（含重排与扩展）；"
                "不包含模型生成，也不包含数据库快照与索引加载时间"
            ),
            "p95_method": "nearest-rank: sorted[ceil(0.95*n)-1]",
            "excludes_generation": True,
        },
    }


__all__ = ["build_config"]
