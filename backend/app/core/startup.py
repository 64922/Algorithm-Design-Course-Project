from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from pydantic import ValidationError
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from app.agent import models as _agent_models  # noqa: F401
from app.conversation import models as _conversation_models  # noqa: F401
from app.core.capabilities import Capability, evaluate_capabilities, missing_capabilities
from app.core.config import Settings, format_config_error
from app.database.base import Base
from app.database.migrate import current_revision, head_revision
from app.database.session import Database
from app.rag import models as _rag_models  # noqa: F401
from app.railway import models as _railway_models  # noqa: F401
from app.ticketing import models as _ticketing_models  # noqa: F401
from app.trips import models as _trips_models  # noqa: F401

CheckState = Literal["OK", "FAILED"]
CheckName = Literal["configuration", "database", "migrations", "models", "indexes"]
CHECK_NAMES: tuple[CheckName, ...] = (
    "configuration",
    "database",
    "migrations",
    "models",
    "indexes",
)


@dataclass(frozen=True)
class Issue:
    code: str
    message: str


@dataclass(frozen=True)
class RuntimeReport:
    checks: dict[str, CheckState]
    issues: list[Issue]
    capabilities: dict[str, Capability]

    @property
    def ready(self) -> bool:
        return all(state == "OK" for state in self.checks.values())

    @property
    def missing_capabilities(self) -> list[str]:
        return missing_capabilities(self.capabilities)


def inspect_runtime(database: Database, settings: Settings) -> RuntimeReport:
    """检查必需运行条件；缺失的可选能力单独报告，不阻塞本地启动。"""

    checks: dict[str, CheckState] = {name: "OK" for name in CHECK_NAMES}
    issues: list[Issue] = []
    capabilities = evaluate_capabilities(settings)

    if not settings.sqlite_path.exists():
        for name in ("database", "migrations", "models", "indexes"):
            checks[name] = "FAILED"
        issues.append(Issue("database_missing", "数据库尚未初始化，请运行 scripts/setup.ps1"))
        return RuntimeReport(checks=checks, issues=issues, capabilities=capabilities)

    try:
        _inspect_database(database, checks, issues)
    except SQLAlchemyError:
        for name in ("database", "migrations", "models", "indexes"):
            checks[name] = "FAILED"
        issues.append(
            Issue("database_unavailable", "无法连接数据库，请检查配置并运行 scripts/setup.ps1")
        )

    return RuntimeReport(checks=checks, issues=issues, capabilities=capabilities)


def _inspect_database(
    database: Database,
    checks: dict[str, CheckState],
    issues: list[Issue],
) -> None:
    revision = current_revision(database.engine)
    expected_head = head_revision()
    if revision is None:
        checks["migrations"] = "FAILED"
        issues.append(Issue("migrations_pending", "数据库尚未执行迁移，请运行 scripts/setup.ps1"))
    elif revision != expected_head:
        checks["migrations"] = "FAILED"
        issues.append(
            Issue(
                "migration_version_mismatch",
                "数据库迁移版本与当前程序不一致，请运行 scripts/setup.ps1",
            )
        )

    inspector = inspect(database.engine)
    existing_tables = set(inspector.get_table_names())
    expected_tables = set(Base.metadata.tables)
    missing_tables = sorted(expected_tables - existing_tables)
    if missing_tables:
        checks["models"] = "FAILED"
        issues.append(Issue("models_missing", "数据库缺少数据表，请运行 scripts/setup.ps1"))

    missing_columns: list[str] = []
    for table_name in sorted(expected_tables & existing_tables):
        table = Base.metadata.tables[table_name]
        actual_columns = {column["name"] for column in inspector.get_columns(table_name)}
        expected_columns = {column.name for column in table.columns}
        for column_name in sorted(expected_columns - actual_columns):
            missing_columns.append(f"{table_name}.{column_name}")
    if missing_columns:
        checks["models"] = "FAILED"
        issues.append(
            Issue("model_schema_mismatch", "数据库字段与当前模型不一致，请运行 scripts/setup.ps1")
        )

    missing_indexes: list[str] = []
    for table_name in sorted(expected_tables & existing_tables):
        table = Base.metadata.tables[table_name]
        actual_indexes = {index["name"] for index in inspector.get_indexes(table_name)}
        for index in sorted(table.indexes, key=lambda item: str(item.name)):
            if index.name and index.name not in actual_indexes:
                missing_indexes.append(str(index.name))
    if missing_indexes:
        checks["indexes"] = "FAILED"
        issues.append(Issue("indexes_missing", "数据库缺少必要索引，请运行 scripts/setup.ps1"))


def main() -> int:
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        report = inspect_runtime(database, settings)
    finally:
        database.dispose()

    for name, state in report.checks.items():
        print(f"{name}: {state}")
    if not report.ready:
        for issue in report.issues:
            print(f"启动检查失败：{issue.message}", file=sys.stderr)
        return 1

    missing = report.missing_capabilities
    if missing:
        labels = "、".join(report.capabilities[name].label for name in missing)
        print(f"启动检查通过；以下可选能力尚未就绪：{labels}")
    else:
        print("启动检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
