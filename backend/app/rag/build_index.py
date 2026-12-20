"""从数据库构建本地知识检索索引（幂等、先校验后原子切换，失败保留旧版）。

用法（backend 目录）::

    python -m app.rag.build_index
    python -m app.rag.build_index --database-url sqlite:///... --index-dir ...
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import Settings, format_config_error  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.bm25 import build_bm25  # noqa: E402
from app.rag.errors import (  # noqa: E402
    KnowledgeIndexBuildError,
    KnowledgeIndexError,
    KnowledgeIndexInvalid,
    KnowledgeIndexUnavailable,
    KnowledgeValidationError,
)
from app.rag.index_format import (  # noqa: E402
    BM25_FILENAME,
    CHUNKS_FILENAME,
    CURRENT_FILENAME,
    INDEX_FORMAT_VERSION,
    MANIFEST_FILENAME,
    VECTORS_FILENAME,
    VERSIONS_DIRNAME,
    CurrentPointer,
    EmbeddingMeta,
    IndexCounts,
    IndexFileEntry,
    IndexFiles,
    IndexManifest,
    canonical_json,
    chunk_search_text,
    chunks_payload,
    sha256_hex,
    validate_index_payloads,
)
from app.rag.index_store import (  # noqa: E402
    LoadedIndex,
    load_corpus_snapshot,
    load_index,
    load_version_directory,
)
from app.rag.model_runtime import (  # noqa: E402
    BgeEncoder,
    ModelRuntimeError,
    PassageEncoder,
)
from app.rag.tokenization import TOKENIZER_VERSION, tokenize  # noqa: E402


@dataclass(frozen=True)
class IndexBuildSummary:
    status: Literal["built", "unchanged"]
    generation: str
    documents: int
    chunks: int
    dimension: int
    previous_generation: str | None


def _embedding_meta(encoder: PassageEncoder) -> EmbeddingMeta:
    return EmbeddingMeta(
        model=str(getattr(encoder, "model_id", "unknown")),
        query_instruction_version=str(
            getattr(encoder, "query_instruction_version", "none")
        ),
    )


def _normalize_vectors(raw: np.ndarray, expected_rows: int) -> np.ndarray:
    if raw.ndim != 2 or raw.shape[0] != expected_rows or raw.shape[1] < 1:
        raise KnowledgeIndexBuildError("向量编码输出形状不合法，旧版索引保持不变")
    if not bool(np.all(np.isfinite(raw))):
        raise KnowledgeIndexBuildError("向量编码输出包含非有限值，旧版索引保持不变")
    norms = np.linalg.norm(raw.astype(np.float64), axis=1)
    if bool(np.any(norms <= 0.0)):
        raise KnowledgeIndexBuildError("向量编码输出包含零向量，旧版索引保持不变")
    normalized: np.ndarray = np.asarray(
        raw.astype(np.float64) / norms[:, None], dtype=np.float32
    )
    if not bool(np.all(np.isfinite(normalized))):
        raise KnowledgeIndexBuildError("向量归一化失败，旧版索引保持不变")
    if bool(np.any(np.abs(np.linalg.norm(normalized.astype(np.float64), axis=1) - 1.0) > 1e-3)):
        raise KnowledgeIndexBuildError("向量归一化校验失败，旧版索引保持不变")
    return normalized


def _write_file(path: Path, data: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _file_entry(data: bytes, rows: int, dimension: int | None = None) -> IndexFileEntry:
    return IndexFileEntry(sha256=sha256_hex(data), rows=rows, dimension=dimension)


def build_knowledge_index(
    database: Database,
    index_dir: Path,
    encoder: PassageEncoder,
) -> IndexBuildSummary:
    root = Path(index_dir)
    try:
        with database.session() as session:
            snapshot = load_corpus_snapshot(session)
    except KnowledgeValidationError as error:
        raise KnowledgeIndexBuildError(
            "当前知识库资料校验失败，旧版索引保持不变"
        ) from error
    if not snapshot.chunks:
        raise KnowledgeIndexBuildError(
            "知识库中没有可索引的已启用且已核验片段，请先导入知识"
        )
    embedding_meta = _embedding_meta(encoder)
    previous: LoadedIndex | None = None
    try:
        previous = load_index(root)
    except (KnowledgeIndexUnavailable, KnowledgeIndexInvalid):
        previous = None
    if (
        previous is not None
        and previous.manifest.corpus_fingerprint == snapshot.fingerprint
        and previous.manifest.tokenizer_version == TOKENIZER_VERSION
        and previous.manifest.embedding == embedding_meta
    ):
        return IndexBuildSummary(
            status="unchanged",
            generation=previous.generation,
            documents=len(snapshot.documents),
            chunks=len(snapshot.chunks),
            dimension=previous.manifest.dimension,
            previous_generation=previous.generation,
        )

    documents_by_id = {
        document.document_id: document for document in snapshot.documents
    }
    texts = [
        chunk_search_text(documents_by_id[chunk.document_id], chunk)
        for chunk in snapshot.chunks
    ]
    try:
        raw_vectors = np.asarray(encoder.encode_documents(texts), dtype=np.float32)
    except ModelRuntimeError as error:
        message = (
            "向量检索模型缺失或尚未安装，旧版索引保持不变"
            if error.reason_code == "MODEL_MISSING"
            else "向量编码失败，旧版索引保持不变"
        )
        raise KnowledgeIndexBuildError(message) from error
    except Exception as error:
        raise KnowledgeIndexBuildError("向量编码失败，旧版索引保持不变") from error
    vectors = _normalize_vectors(raw_vectors, len(snapshot.chunks))

    chunks_bytes = canonical_json(
        chunks_payload(snapshot.documents, snapshot.chunks)
    ).encode("utf-8")
    bm25 = build_bm25([tokenize(text) for text in texts])
    bm25_bytes = canonical_json(bm25.to_payload()).encode("utf-8")
    vector_buffer = io.BytesIO()
    np.save(vector_buffer, vectors, allow_pickle=False)
    vectors_bytes = vector_buffer.getvalue()
    dimension = int(vectors.shape[1])
    manifest = IndexManifest(
        index_format_version=INDEX_FORMAT_VERSION,
        tokenizer_version=TOKENIZER_VERSION,
        embedding=embedding_meta,
        counts=IndexCounts(
            documents=len(snapshot.documents), chunks=len(snapshot.chunks)
        ),
        dimension=dimension,
        corpus_fingerprint=snapshot.fingerprint,
        files=IndexFiles(
            chunks=_file_entry(chunks_bytes, len(snapshot.documents)),
            bm25=_file_entry(bm25_bytes, len(snapshot.chunks)),
            vectors=_file_entry(vectors_bytes, len(snapshot.chunks), dimension),
        ),
    )
    try:
        validate_index_payloads(
            json.loads(chunks_bytes.decode("utf-8")),
            json.loads(bm25_bytes.decode("utf-8")),
            vectors,
            manifest,
        )
    except (ValueError, ValidationError) as error:
        raise KnowledgeIndexBuildError("索引内容校验失败，旧版索引保持不变") from error

    manifest_bytes = canonical_json(
        manifest.model_dump(mode="json", by_alias=True)
    ).encode("utf-8")
    manifest_sha256 = sha256_hex(manifest_bytes)
    generation = manifest_sha256[:16]

    try:
        root.mkdir(parents=True, exist_ok=True)
        versions_root = root / VERSIONS_DIRNAME
        versions_root.mkdir(exist_ok=True)
        target = versions_root / generation
        target_ready = False
        if target.exists():
            try:
                existing = load_version_directory(
                    target, expected_generation=generation
                )
                if existing.manifest == manifest:
                    target_ready = True
            except KnowledgeIndexInvalid:
                target_ready = False
        if not target_ready:
            staging = root / f".staging-{uuid.uuid4().hex}"
            staging.mkdir(parents=False, exist_ok=False)
            try:
                _write_file(staging / CHUNKS_FILENAME, chunks_bytes)
                _write_file(staging / BM25_FILENAME, bm25_bytes)
                _write_file(staging / VECTORS_FILENAME, vectors_bytes)
                _write_file(staging / MANIFEST_FILENAME, manifest_bytes)
                try:
                    load_version_directory(staging, expected_generation=generation)
                except KnowledgeIndexInvalid as error:
                    raise KnowledgeIndexBuildError(
                        "索引写入后校验失败，旧版索引保持不变"
                    ) from error
                if target.exists():
                    backup = root / f".invalid-{uuid.uuid4().hex}"
                    target.rename(backup)
                    try:
                        staging.rename(target)
                    except OSError:
                        backup.rename(target)
                        raise
                    shutil.rmtree(backup, ignore_errors=True)
                else:
                    staging.rename(target)
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
        pointer = CurrentPointer(
            index_format_version=INDEX_FORMAT_VERSION,
            generation=generation,
            manifest_sha256=manifest_sha256,
        )
        pointer_bytes = canonical_json(pointer.model_dump(mode="json")).encode("utf-8")
        temp_pointer = root / f".current-{uuid.uuid4().hex}.tmp"
        try:
            _write_file(temp_pointer, pointer_bytes)
            os.replace(temp_pointer, root / CURRENT_FILENAME)
        finally:
            if temp_pointer.exists():
                temp_pointer.unlink(missing_ok=True)
    except KnowledgeIndexError:
        raise
    except OSError as error:
        raise KnowledgeIndexBuildError("索引文件写入失败，旧版索引保持不变") from error

    return IndexBuildSummary(
        status="built",
        generation=generation,
        documents=len(snapshot.documents),
        chunks=len(snapshot.chunks),
        dimension=dimension,
        previous_generation=previous.generation if previous is not None else None,
    )


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def main(
    argv: Sequence[str] | None = None, *, encoder: PassageEncoder | None = None
) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(
        description="从数据库构建铁路知识检索索引（幂等、原子切换）"
    )
    parser.add_argument("--database-url", default=None, help="覆盖 RAILMIND_DATABASE_URL")
    parser.add_argument("--index-dir", type=Path, default=None, help="索引输出目录")
    parser.add_argument(
        "--embedding-model-dir",
        type=Path,
        default=None,
        help="本地 BGE-small-zh-v1.5 模型目录",
    )
    args = parser.parse_args(argv)
    overrides: dict[str, object] = {}
    if args.database_url:
        overrides["database_url"] = args.database_url
    if args.index_dir:
        overrides["knowledge_index_dir"] = Path(args.index_dir)
    if args.embedding_model_dir:
        overrides["knowledge_embedding_model_dir"] = Path(args.embedding_model_dir)
    try:
        settings = (
            Settings(_env_file=None, **overrides)  # type: ignore[arg-type]
            if overrides
            else Settings()
        )
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        selected_encoder = encoder or BgeEncoder(settings.knowledge_embedding_model_dir)
        summary = build_knowledge_index(
            database, settings.knowledge_index_dir, selected_encoder
        )
    except KnowledgeIndexError as error:
        print(f"索引构建失败：{error}", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "索引构建失败：数据库不可用或尚未迁移，请先运行数据库迁移",
            file=sys.stderr,
        )
        return 1
    finally:
        database.dispose()

    if summary.status == "unchanged":
        print(
            f"索引未变化：generation={summary.generation}，文档 {summary.documents}，"
            f"片段 {summary.chunks}，维度 {summary.dimension}"
        )
    else:
        print(
            f"索引构建完成：generation={summary.generation}，文档 {summary.documents}，"
            f"片段 {summary.chunks}，维度 {summary.dimension}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
