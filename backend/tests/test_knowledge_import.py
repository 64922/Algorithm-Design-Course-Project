from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest
from knowledge_test_support import import_sample, sample_chunk, sample_meta, write_corpus
from sqlalchemy import select

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.rag.errors import KnowledgeImportError
from app.rag.importer import (
    DEFAULT_SOURCE_DIR,
    KNOWLEDGE_NAMESPACE,
    ChunkInput,
    DocumentMeta,
    compute_content_hash,
    document_id_for,
    import_knowledge,
)
from app.rag.models import KnowledgeChunk, KnowledgeDocument


def _open(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    return Database(settings)


def test_fixed_knowledge_catalog_import_is_idempotent_and_auditable(
    settings: Settings,
) -> None:
    database = _open(settings)
    try:
        first = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert first.ok is True
        assert first.documents_inserted == 8
        assert first.chunks_inserted == 68
        assert first.documents_conflict == 0 and first.documents_failed == 0

        with database.session() as session:
            documents = list(session.scalars(select(KnowledgeDocument)))
            assert len(documents) == 8
            ids_before = sorted(str(item.id) for item in documents)
            chunk_ids_before = sorted(
                str(item) for item in session.scalars(select(KnowledgeChunk.id))
            )
            assert len(chunk_ids_before) == 68
            by_title = {item.title: item for item in documents}
            for title in ("车票的种类", "售票窗口退票", "改签", "学生", "随身携带品", "进出站"):
                doc = by_title[title]
                assert doc.category in (
                    "购票服务",
                    "退票与改签",
                    "优惠与特殊票种",
                    "行李与物品",
                    "进站与乘车",
                )
                assert doc.effective_at is None and doc.expires_at is None
                assert doc.verified_at == date(2026, 12, 20)
                assert doc.enabled is True
                assert doc.unavailable_reason is None
                assert len(doc.content_hash) == 64
                assert doc.id == document_id_for(doc.source_url, doc.version)

            regulation = by_title["铁路旅客运输规程"]
            assert regulation.version == "2026-06-01"
            assert regulation.effective_at == date(2026, 6, 1)
            assert regulation.expires_at is None
            assert regulation.verified_at == date(2026, 12, 20)

            disabled = by_title["铁路旅客禁止、限制携带和托运物品目录"]
            assert disabled.enabled is False
            assert disabled.verified_at is None
            assert disabled.effective_at == date(2022, 7, 1)
            assert disabled.expires_at is None
            assert disabled.unavailable_reason
            assert (
                session.scalars(
                    select(KnowledgeChunk).where(KnowledgeChunk.document_id == disabled.id)
                ).all()
                == []
            )

            clauses = list(
                session.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.document_id == regulation.id)
                    .order_by(KnowledgeChunk.position)
                )
            )
            assert [item.position for item in clauses] == list(range(1, 17))
            by_section = {item.section.split(" > ")[-1]: item for item in clauses}
            article_50 = next(
                item for item in clauses if item.location.startswith("第五十条（引导句")
            )
            article_33 = next(item for item in clauses if "第三十三条" in item.section)
            assert article_33.related_ids == [str(article_50.id)]
            assert article_50.content.startswith("第五十条")
            assert "不收退票费" in article_50.content
            children = [item for item in clauses if item.parent_id == article_50.id]
            assert len(children) == 4
            assert [child.content[:3] for child in children] == [
                "（一）",
                "（二）",
                "（三）",
                "（四）",
            ]
            article_45 = next(item for item in clauses if "第四十五条" in item.section)
            article_46 = next(item for item in clauses if "第四十六条" in item.section)
            article_51 = next(item for item in clauses if "第五十一条" in item.section)
            assert article_51.related_ids == [str(article_45.id), str(article_46.id)]
            article_92 = next(item for item in clauses if "第九十二条" in item.section)
            assert article_92.related_ids == [str(article_50.id)]
            assert all(item.location for item in clauses)
            assert "第五十条" in by_section

            refund = by_title["售票窗口退票"]
            refund_chunks = list(
                session.scalars(
                    select(KnowledgeChunk)
                    .where(KnowledgeChunk.document_id == refund.id)
                    .order_by(KnowledgeChunk.position)
                )
            )
            no_refund = next(item for item in refund_chunks if "哪些情况不办理退票" in item.section)
            assert "3. 哪些情况不办理退票？" in no_refund.content
            for item_text in ("车票发站开车后", "开车后改签的车票", "加收的票款", "车补车票"):
                assert item_text in no_refund.content

        second = import_knowledge(DEFAULT_SOURCE_DIR, database)
        assert second.ok is True
        assert second.documents_inserted == 0
        assert second.documents_unchanged == 8
        assert second.chunks_inserted == 0
        assert second.chunks_existing == 68
        with database.session() as session:
            current_ids = sorted(
                str(item.id) for item in session.scalars(select(KnowledgeDocument))
            )
            assert current_ids == ids_before
            assert (
                sorted(str(item) for item in session.scalars(select(KnowledgeChunk.id)))
                == chunk_ids_before
            )
    finally:
        database.dispose()


def test_new_version_preserves_history_and_same_version_conflict_is_rejected(
    settings: Settings, tmp_path: Path
) -> None:
    database = _open(settings)
    try:
        source = tmp_path / "kb"
        meta = sample_meta()
        write_corpus(source, [(meta, [sample_chunk("qa-1", 1, "第一版原文")])])
        first = import_knowledge(source, database)
        assert first.ok is True
        old_doc_id = document_id_for(str(meta["source_url"]), "2026-12-20")

        with database.session() as session:
            old_chunk = session.scalars(select(KnowledgeChunk)).one()
            old_chunk_id = old_chunk.id
            old_hash = session.get(KnowledgeDocument, old_doc_id).content_hash  # type: ignore[union-attr]

        write_corpus(source, [(meta, [sample_chunk("qa-1", 1, "篡改后的同版本内容")])])
        conflict = import_knowledge(source, database)
        assert conflict.ok is False
        assert conflict.documents_conflict == 1
        assert conflict.results[0].message
        with database.session() as session:
            assert session.scalars(select(KnowledgeDocument)).all().__len__() == 1
            stored_doc = session.get(KnowledgeDocument, old_doc_id)
            assert stored_doc is not None and stored_doc.content_hash == old_hash
            stored_chunk = session.scalars(select(KnowledgeChunk)).one()
            assert stored_chunk.id == old_chunk_id
            assert stored_chunk.content == "第一版原文"

        new_meta = sample_meta(version="2026-12-21")
        write_corpus(source, [(new_meta, [sample_chunk("qa-1", 1, "第二版原文")])])
        second = import_knowledge(source, database)
        assert second.ok is True
        assert second.documents_inserted == 1
        with database.session() as session:
            docs = list(session.scalars(select(KnowledgeDocument)))
            assert len(docs) == 2
            old = session.get(KnowledgeDocument, old_doc_id)
            assert old is not None and old.version == "2026-12-20"
            old_chunk = session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id == old_doc_id)
            ).one()
            assert old_chunk.id == old_chunk_id and old_chunk.content == "第一版原文"
    finally:
        database.dispose()


def test_reordered_chunks_and_metadata_keys_are_idempotent(
    settings: Settings, tmp_path: Path
) -> None:
    database = _open(settings)
    try:
        source = tmp_path / "kb"
        meta = sample_meta()
        chunks = [
            sample_chunk("qa-2", 2, "第二问原文", section="测试 > 问答 2"),
            sample_chunk("qa-1", 1, "第一问原文", section="测试 > 问答 1"),
        ]
        write_corpus(source, [(meta, chunks)])
        first = import_knowledge(source, database)
        assert first.ok is True and first.documents_inserted == 1
        with database.session() as session:
            doc = session.scalars(select(KnowledgeDocument)).one()
            doc_id = doc.id
            first_hash = doc.content_hash
            first_chunk_ids = {
                (item.position, str(item.id))
                for item in session.scalars(select(KnowledgeChunk))
            }

        reversed_meta = dict(reversed(list(meta.items())))
        write_corpus(
            source,
            [(reversed_meta, [chunks[1], chunks[0]])],
        )
        second = import_knowledge(source, database)
        assert second.ok is True
        assert second.documents_unchanged == 1
        assert second.chunks_existing == 2
        with database.session() as session:
            doc = session.scalars(select(KnowledgeDocument)).one()
            assert doc.id == doc_id
            assert doc.content_hash == first_hash
            assert {
                (item.position, str(item.id))
                for item in session.scalars(select(KnowledgeChunk))
            } == first_chunk_ids
    finally:
        database.dispose()


def test_table_header_and_units_are_preserved_in_chunk_content(
    settings: Settings, tmp_path: Path
) -> None:
    database = _open(settings)
    try:
        source = tmp_path / "kb"
        meta = sample_meta(title="表格资料")
        table = {
            "caption": "学生优惠票票价标准",
            "headers": ["席别", "票价比例"],
            "units": ["", "%"],
            "rows": [["二等座", "75"], ["普速硬座", "50"]],
        }
        write_corpus(
            source,
            [(meta, [sample_chunk("qa-1", 1, "票价标准如下：", table=table)])],
        )
        summary = import_knowledge(source, database)
        assert summary.ok is True
        with database.session() as session:
            chunk = session.scalars(select(KnowledgeChunk)).one()
            assert "票价标准如下：" in chunk.content
            assert "学生优惠票票价标准" in chunk.content
            assert "| 席别 | 票价比例（%） |" in chunk.content
            assert "| --- | --- |" in chunk.content
            assert "| 二等座 | 75 |" in chunk.content
            assert "| 普速硬座 | 50 |" in chunk.content
            doc = session.scalars(select(KnowledgeDocument)).one()
            stored_hash = doc.content_hash

        loaded_meta = DocumentMeta.model_validate({**meta, "file": "documents/doc-a.json"})
        loaded_chunk = ChunkInput.model_validate(
            sample_chunk("qa-1", 1, "票价标准如下：", table=table)
        )
        assert compute_content_hash(loaded_meta, [loaded_chunk]) == stored_hash
    finally:
        database.dispose()


@pytest.mark.parametrize(
    ("case", "overrides", "chunks"),
    [
        ("duplicate-position", {}, [sample_chunk("qa-1", 1, "甲"), sample_chunk("qa-2", 1, "乙")]),
        ("missing-parent", {}, [sample_chunk("qa-1", 1, "甲", parent_key="missing")]),
        ("self-parent", {}, [sample_chunk("qa-1", 1, "甲", parent_key="qa-1")]),
        ("unresolved-ref", {}, [sample_chunk("qa-1", 1, "甲", related_keys=["missing"])]),
        ("self-ref", {}, [sample_chunk("qa-1", 1, "甲", related_keys=["qa-1"])]),
        (
            "disabled-with-chunks",
            {"enabled": False, "verified_at": None, "unavailable_reason": "未核验"},
            [sample_chunk("qa-1", 1, "不得导入")],
        ),
        ("empty-content", {}, [sample_chunk("qa-1", 1, "   ")]),
        ("invalid-category", {"category": "不存在"}, [sample_chunk("qa-1", 1, "甲")]),
        ("missing-title", {"title": ""}, [sample_chunk("qa-1", 1, "甲")]),
        ("missing-keywords", {"keywords": []}, [sample_chunk("qa-1", 1, "甲")]),
        ("enabled-no-chunks", {}, None),
        (
            "table-unit-mismatch",
            {},
            [
                sample_chunk(
                    "qa-1",
                    1,
                    "表格",
                    table={"headers": ["甲", "乙"], "units": ["%"], "rows": [["1", "2"]]},
                )
            ],
        ),
        (
            "table-row-mismatch",
            {},
            [
                sample_chunk(
                    "qa-1",
                    1,
                    "表格",
                    table={"headers": ["甲", "乙"], "rows": [["1"]]},
                )
            ],
        ),
    ],
)
def test_invalid_document_fails_without_writing_any_rows(
    settings: Settings,
    tmp_path: Path,
    case: str,
    overrides: dict[str, object],
    chunks: list[dict[str, object]] | None,
) -> None:
    source = tmp_path / case
    meta = sample_meta(
        id=f"case-{case}",
        source_url=f"https://example.test/cases/{case}.html",
        **overrides,
    )
    write_corpus(source, [(meta, chunks)])
    summary = import_sample(settings, source)
    assert summary.documents_inserted == 0
    assert summary.documents_failed == 1
    assert summary.ok is False
    assert summary.results[0].status == "failed"
    assert summary.results[0].message

    database = Database(settings)
    try:
        with database.session() as session:
            assert session.scalars(select(KnowledgeDocument)).all() == []
            assert session.scalars(select(KnowledgeChunk)).all() == []
    finally:
        database.dispose()


def test_failed_reimport_preserves_existing_document_and_chunks(
    settings: Settings, tmp_path: Path
) -> None:
    database = _open(settings)
    try:
        source = tmp_path / "kb"
        meta = sample_meta()
        write_corpus(source, [(meta, [sample_chunk("qa-1", 1, "原可用内容")])])
        assert import_knowledge(source, database).ok is True
        write_corpus(
            source,
            [(meta, [sample_chunk("qa-1", 1, "新内容"), sample_chunk("qa-2", 1, "重复位置")])],
        )
        failed = import_knowledge(source, database)
        assert failed.documents_failed == 1 and failed.ok is False
        with database.session() as session:
            chunk = session.scalars(select(KnowledgeChunk)).one()
            assert chunk.content == "原可用内容"
    finally:
        database.dispose()


def test_catalog_level_errors_do_not_write_database(settings: Settings, tmp_path: Path) -> None:
    database = _open(settings)
    try:
        source = tmp_path / "bad-catalog"
        write_corpus(
            source,
            [(sample_meta(), [sample_chunk("qa-1", 1, "正文")])],
            categories=["购票服务", "退票与改签"],
        )
        with pytest.raises(KnowledgeImportError, match="六类"):
            import_knowledge(source, database)
        with database.session() as session:
            assert session.scalars(select(KnowledgeDocument)).all() == []

        (source / "catalog.json").write_text("{不是 JSON", encoding="utf-8")
        with pytest.raises(KnowledgeImportError, match="JSON"):
            import_knowledge(source, database)
    finally:
        database.dispose()


def test_document_id_and_content_hash_are_stable_for_same_inputs(
    settings: Settings, tmp_path: Path
) -> None:
    database = _open(settings)
    try:
        meta = sample_meta()
        chunks = [sample_chunk("qa-1", 1, "同一内容")]
        source1 = write_corpus(tmp_path / "one", [(meta, chunks)])
        source2 = write_corpus(tmp_path / "two", [(meta, chunks)])
        first = import_knowledge(source1, database)
        assert first.documents_inserted == 1
        with database.session() as session:
            doc = session.scalars(select(KnowledgeDocument)).one()
            stored = (doc.id, doc.content_hash)
        second = import_knowledge(source2, database)
        assert second.documents_unchanged == 1
        assert second.documents_inserted == 0
        with database.session() as session:
            doc = session.scalars(select(KnowledgeDocument)).one()
            assert (doc.id, doc.content_hash) == stored
            assert doc.id == uuid.uuid5(
                KNOWLEDGE_NAMESPACE,
                f"document:{meta['source_url']}:2026-12-20",
            )
    finally:
        database.dispose()
