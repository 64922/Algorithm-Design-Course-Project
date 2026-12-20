from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from knowledge_test_support import insert_historical_document
from rag_retrieval_support import (
    FIXED_STUDENT_URL,
    HashingEncoder,
    WeightedReranker,
    prepare_fixed_database,
)

from app.core.config import PROJECT_ROOT, Settings
from app.rag import build_index as build_cli
from app.rag.build_index import build_knowledge_index
from app.rag.errors import KnowledgeIndexBuildError, KnowledgeIndexInvalid
from app.rag.index_format import (
    BM25_FILENAME,
    CHUNKS_FILENAME,
    CURRENT_FILENAME,
    MANIFEST_FILENAME,
    VECTORS_FILENAME,
    IndexCounts,
    validate_index_payloads,
)
from app.rag.index_store import load_index
from app.rag.model_runtime import BgeEncoder, BgeReranker, ModelRuntimeError
from app.rag.tool_schemas import SearchRailwayKnowledgeInput
from app.rag.tools import KnowledgeToolService

BACKEND = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 20, 4, 0, tzinfo=UTC)
GENERATION_PATTERN = re.compile(r"^[0-9a-f]{16}$")


@pytest.fixture
def fixed_database(settings: Settings):
    database = prepare_fixed_database(settings)
    try:
        yield database
    finally:
        database.dispose()


class InvalidOutputEncoder(HashingEncoder):
    def __init__(self, output: np.ndarray, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self._output = output

    def encode_documents(self, texts):  # type: ignore[no-untyped-def]
        return self._output


def _cli_environment(database_url: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "RAILMIND_HOST",
        "RAILMIND_PORT",
        "RAILMIND_APP_MODE",
        "RAILMIND_FRONTEND_DIST",
        "RAILMIND_NLP_MODEL_DIR",
        "RAILMIND_KNOWLEDGE_INDEX_DIR",
        "RAILMIND_KNOWLEDGE_EMBEDDING_MODEL_DIR",
        "RAILMIND_KNOWLEDGE_RERANKER_MODEL_DIR",
        "RAILMIND_SPEECH_MODEL_DIR",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_MODEL",
        "RAILWAY_API_KEY",
        "RAILMIND_DATABASE_URL",
    ):
        env.pop(key, None)
    env["RAILMIND_DATABASE_URL"] = database_url
    env["DEEPSEEK_API_KEY"] = ""
    env["RAILWAY_API_KEY"] = ""
    return env


def test_index_build_is_idempotent_and_switches_to_new_generation_atomically(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    index_dir = settings.knowledge_index_dir
    first = build_knowledge_index(fixed_database, index_dir, encoder)
    assert first.status == "built"
    assert first.documents == 7
    assert first.chunks == 68
    assert first.dimension == 128
    assert first.previous_generation is None
    assert GENERATION_PATTERN.match(first.generation)

    current_path = index_dir / CURRENT_FILENAME
    current_bytes = current_path.read_bytes()
    version_dir = index_dir / "versions" / first.generation
    assert (version_dir / MANIFEST_FILENAME).is_file()
    assert (version_dir / CHUNKS_FILENAME).is_file()
    assert (version_dir / BM25_FILENAME).is_file()
    assert (version_dir / VECTORS_FILENAME).is_file()
    pointer = json.loads(current_bytes.decode("utf-8"))
    assert pointer["generation"] == first.generation
    assert pointer["manifest_sha256"].startswith(first.generation)

    loaded = load_index(index_dir)
    assert loaded.generation == first.generation
    assert len(loaded.documents) == 7
    assert len(loaded.chunks) == 68
    assert loaded.vectors.dtype == np.float32
    assert loaded.vectors.shape == (68, 128)
    assert np.allclose(np.linalg.norm(loaded.vectors.astype(np.float64), axis=1), 1.0, atol=1e-4)
    assert set(loaded.chunks_by_id) == {chunk.chunk_id for chunk in loaded.chunks}
    assert loaded.manifest.counts.documents == 7
    assert loaded.manifest.counts.chunks == 68
    assert loaded.manifest.index_format_version == 1

    second = build_knowledge_index(fixed_database, index_dir, encoder)
    assert second.status == "unchanged"
    assert second.generation == first.generation
    assert second.previous_generation == first.generation
    assert current_path.read_bytes() == current_bytes
    assert len(list((index_dir / "versions").iterdir())) == 1

    insert_historical_document(
        fixed_database,
        source_url=FIXED_STUDENT_URL,
        version="2025-06-01",
        title="学生",
        effective_at="2025-01-01",
        expires_at="2025-12-31",
        verified_at="2026-12-20",
        content="历史版本：学生优惠票每学年可购买四次单程学生优惠票。",
    )
    third = build_knowledge_index(fixed_database, index_dir, encoder)
    assert third.status == "built"
    assert third.generation != first.generation
    assert third.previous_generation == first.generation
    assert third.documents == 8
    assert third.chunks == 69
    assert (index_dir / "versions" / first.generation).is_dir()
    assert load_index(index_dir).generation == third.generation
    assert len(load_index(index_dir).chunks) == 69
    assert not list(index_dir.glob(".staging-*"))


def test_failed_build_keeps_previous_generation_and_cleans_staging(
    settings: Settings, fixed_database
) -> None:
    index_dir = settings.knowledge_index_dir
    encoder = HashingEncoder()
    first = build_knowledge_index(fixed_database, index_dir, encoder)
    current_path = index_dir / CURRENT_FILENAME
    current_bytes = current_path.read_bytes()
    before_bytes = {
        name: (index_dir / "versions" / first.generation / name).read_bytes()
        for name in (MANIFEST_FILENAME, CHUNKS_FILENAME, BM25_FILENAME, VECTORS_FILENAME)
    }

    # 换一个模型标识以强制重建，但编码器报告模型缺失。
    missing_model = HashingEncoder(
        model_id="fake-v2", fail=ModelRuntimeError("MODEL_MISSING")
    )
    with pytest.raises(KnowledgeIndexBuildError, match="缺失"):
        build_knowledge_index(fixed_database, index_dir, missing_model)
    assert current_path.read_bytes() == current_bytes
    assert load_index(index_dir).generation == first.generation
    for name, data in before_bytes.items():
        assert (index_dir / "versions" / first.generation / name).read_bytes() == data
    assert not list(index_dir.glob(".staging-*"))

    # 编码器输出行数错误/零向量必须失败并保留旧版（换模型标识强制重建）。
    wrong_shape = InvalidOutputEncoder(
        np.zeros((2, 4), dtype=np.float32), model_id="fake-wrong-shape"
    )
    with pytest.raises(KnowledgeIndexBuildError):
        build_knowledge_index(fixed_database, index_dir, wrong_shape)
    zero_rows = InvalidOutputEncoder(
        np.zeros((68, 128), dtype=np.float32), model_id="fake-zero"
    )
    with pytest.raises(KnowledgeIndexBuildError, match="零向量"):
        build_knowledge_index(fixed_database, index_dir, zero_rows)
    assert current_path.read_bytes() == current_bytes
    assert load_index(index_dir).generation == first.generation

    # 数据库来源或片段对应关系不合法时构建失败，旧版保持可用。
    with sqlite3.connect(settings.sqlite_path) as connection:
        original_url = connection.execute(
            "SELECT source_url FROM knowledge_documents WHERE source_url = ?",
            (FIXED_STUDENT_URL,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE knowledge_documents SET source_url = 'ftp://invalid.example/student' "
            "WHERE source_url = ?",
            (FIXED_STUDENT_URL,),
        )
    with pytest.raises(KnowledgeIndexBuildError, match="校验失败"):
        build_knowledge_index(fixed_database, index_dir, HashingEncoder(model_id="fake-v3"))
    assert current_path.read_bytes() == current_bytes
    assert load_index(index_dir).generation == first.generation

    with sqlite3.connect(settings.sqlite_path) as connection:
        connection.execute(
            "UPDATE knowledge_documents SET source_url = ? WHERE source_url = 'ftp://invalid.example/student'",
            (original_url,),
        )
        connection.execute(
            "UPDATE knowledge_chunks SET related_ids = '[\"not-a-uuid\"]' "
            "WHERE id = (SELECT id FROM knowledge_chunks ORDER BY position LIMIT 1)"
        )
    with pytest.raises(KnowledgeIndexBuildError, match="校验失败"):
        build_knowledge_index(fixed_database, index_dir, HashingEncoder(model_id="fake-v4"))
    assert current_path.read_bytes() == current_bytes
    assert load_index(index_dir).generation == first.generation


def test_loader_rejects_tampering_and_validation_rejects_mismatched_components(
    settings: Settings, fixed_database, tmp_path: Path
) -> None:
    index_dir = settings.knowledge_index_dir
    encoder = HashingEncoder()
    build = build_knowledge_index(fixed_database, index_dir, encoder)
    loaded = load_index(index_dir)
    version_dir = index_dir / "versions" / build.generation

    raw_chunks = json.loads((version_dir / CHUNKS_FILENAME).read_text(encoding="utf-8"))
    raw_bm25 = json.loads((version_dir / BM25_FILENAME).read_text(encoding="utf-8"))
    vectors = np.load(io.BytesIO((version_dir / VECTORS_FILENAME).read_bytes()), allow_pickle=False)
    manifest = loaded.manifest

    with pytest.raises(ValueError, match="行数"):
        validate_index_payloads(
            raw_chunks,
            raw_bm25,
            vectors,
            manifest.model_copy(
                update={
                    "counts": IndexCounts(
                        documents=manifest.counts.documents,
                        chunks=manifest.counts.chunks - 1,
                    )
                }
            ),
        )
    with pytest.raises(ValueError, match="分词版本"):
        validate_index_payloads(
            raw_chunks,
            raw_bm25,
            vectors,
            manifest.model_copy(update={"tokenizer_version": "other-tokenizer"}),
        )
    bad_bm25 = json.loads(json.dumps(raw_bm25))
    bad_bm25["avgdl"] = bad_bm25["avgdl"] + 1.0
    with pytest.raises(ValueError, match="关键词索引与正文不一致"):
        validate_index_payloads(raw_chunks, bad_bm25, vectors, manifest)
    with pytest.raises(ValueError, match="未归一化"):
        validate_index_payloads(raw_chunks, raw_bm25, vectors * 2.0, manifest)
    with pytest.raises(ValueError, match="形状"):
        validate_index_payloads(raw_chunks, raw_bm25, vectors[:-1], manifest)
    bad_chunks = json.loads(json.dumps(raw_chunks))
    bad_chunks["chunks"][0]["related_ids"] = ["00000000-0000-0000-0000-000000000001"]
    with pytest.raises(ValueError, match="交叉引用"):
        validate_index_payloads(bad_chunks, raw_bm25, vectors, manifest)

    for index, tamper in enumerate(
        [
            lambda path: (path / VECTORS_FILENAME).write_bytes(
                (path / VECTORS_FILENAME).read_bytes() + b"x"
            ),
            lambda path: (path / VECTORS_FILENAME).unlink(),
            lambda path: (path / CHUNKS_FILENAME).write_text(
                (path / CHUNKS_FILENAME).read_text(encoding="utf-8").replace("退票", "改写", 1),
                encoding="utf-8",
            ),
            lambda path: (path / "current.json").write_text("{broken", encoding="utf-8"),
        ]
    ):
        copy_dir = tmp_path / f"tampered-{index}"
        shutil.copytree(index_dir, copy_dir)
        if index == 3:
            tamper(copy_dir)
        else:
            tamper(copy_dir / "versions" / build.generation)
        with pytest.raises(KnowledgeIndexInvalid) as error:
            load_index(copy_dir)
        assert str(tmp_path) not in str(error.value)
        assert "索引" in str(error.value)


def test_missing_stale_or_corrupt_index_is_unavailable_without_calling_encoder(
    settings: Settings, fixed_database
) -> None:
    encoder = HashingEncoder()
    reranker = WeightedReranker()
    service = KnowledgeToolService(
        fixed_database,
        index_dir=settings.knowledge_index_dir,
        encoder=encoder,
        reranker=reranker,
        clock=lambda: NOW,
    )
    missing = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )
    assert missing.status.value == "UNAVAILABLE"
    assert missing.data is None
    assert missing.error is not None
    assert missing.error.code == "KNOWLEDGE_INDEX_UNAVAILABLE"
    assert missing.error.retryable is False
    assert "索引" in missing.error.message
    assert str(settings.knowledge_index_dir) not in missing.error.message
    assert encoder.queries == []
    assert reranker.calls == []

    build_knowledge_index(fixed_database, settings.knowledge_index_dir, encoder)
    encoder.queries.clear()
    insert_historical_document(
        fixed_database,
        source_url="https://example.test/new-version",
        version="2026-12-21",
        title="新增版本",
        effective_at="2026-12-01",
        expires_at=None,
        verified_at="2026-12-20",
        content="新增版本退票规则。",
    )
    stale = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )
    assert stale.status.value == "UNAVAILABLE"
    assert stale.data is None
    assert stale.error is not None
    assert stale.error.code == "KNOWLEDGE_INDEX_STALE"
    assert encoder.queries == []
    assert reranker.calls == []

    (settings.knowledge_index_dir / CURRENT_FILENAME).write_text(
        "not-json", encoding="utf-8"
    )
    corrupt = service.search_railway_knowledge(
        SearchRailwayKnowledgeInput(
            original_query="退票费怎么收？",
            resolved_query="退票费怎么收",
        )
    )
    assert corrupt.status.value == "UNAVAILABLE"
    assert corrupt.data is None
    assert corrupt.error is not None
    assert corrupt.error.code == "KNOWLEDGE_INDEX_INVALID"
    assert encoder.queries == []


def test_build_cli_main_is_idempotent_and_reports_failures_without_tracebacks(
    settings: Settings, fixed_database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    encoder = HashingEncoder()
    args = [
        "--database-url",
        settings.database_url,
        "--index-dir",
        str(settings.knowledge_index_dir),
    ]
    assert build_cli.main(args, encoder=encoder) == 0
    out = capsys.readouterr().out
    assert "索引构建完成" in out
    assert "片段 68" in out
    assert build_cli.main(args, encoder=encoder) == 0
    out = capsys.readouterr().out
    assert "索引未变化" in out
    assert (settings.knowledge_index_dir / CURRENT_FILENAME).is_file()

    empty_db = tmp_path / "empty.db"
    code = build_cli.main(
        [
            "--database-url",
            f"sqlite:///{empty_db.as_posix()}",
            "--index-dir",
            str(tmp_path / "empty-index"),
        ],
        encoder=encoder,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "索引构建失败" in captured.err
    assert "Traceback" not in captured.err

    current_bytes = (settings.knowledge_index_dir / CURRENT_FILENAME).read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.rag.build_index",
            "--database-url",
            settings.database_url,
            "--index-dir",
            str(settings.knowledge_index_dir),
            "--embedding-model-dir",
            str(tmp_path / "missing-model"),
        ],
        cwd=BACKEND,
        env=_cli_environment(settings.database_url),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert result.returncode == 1
    assert "索引构建失败" in result.stderr
    assert "缺失" in result.stderr
    assert "Traceback" not in result.stderr
    assert str(tmp_path) not in result.stderr
    assert (settings.knowledge_index_dir / CURRENT_FILENAME).read_bytes() == current_bytes
    assert load_index(settings.knowledge_index_dir).chunks


def test_local_bge_adapters_report_missing_model_without_paths_and_config_defaults(
    tmp_path: Path,
) -> None:
    missing_dir = tmp_path / "secret-model-dir"
    encoder = BgeEncoder(missing_dir)
    with pytest.raises(ModelRuntimeError) as encoder_error:
        encoder.encode_queries(["测试"])
    assert encoder_error.value.reason_code == "MODEL_MISSING"
    assert str(encoder_error.value) == "MODEL_MISSING"
    assert "secret-model-dir" not in str(encoder_error.value)
    assert encoder.degraded_reason is None

    incomplete = tmp_path / "incomplete-model"
    incomplete.mkdir()
    (incomplete / "config.json").write_text("{}", encoding="utf-8")
    reranker = BgeReranker(incomplete)
    with pytest.raises(ModelRuntimeError) as reranker_error:
        reranker.score("退票", ["退票规定"])
    assert reranker_error.value.reason_code == "MODEL_MISSING"
    assert "incomplete-model" not in str(reranker_error.value)

    defaults = Settings(_env_file=None)
    assert (
        defaults.knowledge_embedding_model_dir
        == PROJECT_ROOT / "artifacts" / "models" / "bge-small-zh-v1.5"
    )
    assert (
        defaults.knowledge_reranker_model_dir
        == PROJECT_ROOT / "artifacts" / "models" / "bge-reranker-base"
    )
    assert Path(defaults.knowledge_index_dir) == (
        PROJECT_ROOT / "artifacts" / "indexes" / "knowledge"
    )
