from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from pydantic import ValidationError  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from app.core.config import Settings, format_config_error  # noqa: E402
from app.database.session import Database  # noqa: E402
from app.rag.errors import KnowledgeImportError  # noqa: E402
from app.rag.importer import (  # noqa: E402
    DEFAULT_SOURCE_DIR,
    DocumentImportResult,
    ImportSummary,
    import_knowledge,
)

_STATUS_LABELS = {
    "inserted": "新增",
    "unchanged": "未变化",
    "conflict": "版本冲突，保留原版本",
    "failed": "失败",
}


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def _print_result(result: DocumentImportResult) -> None:
    label = _STATUS_LABELS[result.status]
    name = result.title or result.catalog_id or result.source_url or "未知文档"
    version = result.version or "未知版本"
    detail = ""
    if result.status == "inserted":
        detail = f"，新增片段 {result.chunks_inserted}"
    elif result.status == "unchanged":
        detail = f"，保留片段 {result.chunks_existing}"
    elif result.message:
        detail = f"：{result.message}"
    print(f"[{label}] {name}（{version}）{detail}")


def _print_summary(summary: ImportSummary) -> None:
    print(
        "知识导入完成："
        f"新增文档 {summary.documents_inserted}，"
        f"已有文档 {summary.documents_unchanged}，"
        f"版本冲突 {summary.documents_conflict}，"
        f"失败 {summary.documents_failed}；"
        f"新增片段 {summary.chunks_inserted}，"
        f"已有片段 {summary.chunks_existing}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    _configure_utf8_streams()
    parser = argparse.ArgumentParser(description="导入官方铁路知识清单（幂等、按版本管理）")
    parser.add_argument(
        "--source-dir",
        type=Path,
        default=DEFAULT_SOURCE_DIR,
        help="知识清单目录，默认仓库 data/knowledge",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="覆盖 RAILMIND_DATABASE_URL 的 SQLite 连接串",
    )
    args = parser.parse_args(argv)
    try:
        if args.database_url:
            settings = Settings(_env_file=None, database_url=args.database_url)
        else:
            settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        summary = import_knowledge(Path(args.source_dir), database)
    except KnowledgeImportError as error:
        print(f"知识导入失败：{error}", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "知识导入失败：数据库不可用或尚未迁移，请先运行数据库迁移",
            file=sys.stderr,
        )
        return 1
    finally:
        database.dispose()

    for result in summary.results:
        _print_result(result)
    _print_summary(summary)
    if not summary.ok:
        for result in summary.results:
            if result.status in ("conflict", "failed"):
                name = result.title or result.source_url or "未知文档"
                print(
                    f"知识导入失败：{name}（{result.version}）{result.message or ''}",
                    file=sys.stderr,
                )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
