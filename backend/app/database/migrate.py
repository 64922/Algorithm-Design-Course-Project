from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import Engine, inspect, text

from app.core.config import Settings, format_config_error

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"


def alembic_config(database_url: str | None = None) -> Config:
    config = Config(str(ALEMBIC_INI))
    # 避免 ConfigParser 把 URL 中的 % 当成插值。
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    if database_url is not None:
        config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    else:
        config.set_main_option("sqlalchemy.url", "")
    return config


def head_revision() -> str:
    script = ScriptDirectory.from_config(alembic_config())
    head = script.get_current_head()
    if head is None:
        raise RuntimeError("未找到 Alembic 迁移脚本")
    return str(head)


def upgrade_database(database_url: str) -> None:
    config = alembic_config(database_url)
    command.upgrade(config, "head")


def current_revision(engine: Engine) -> str | None:
    if not inspect(engine).has_table("alembic_version"):
        return None
    with engine.connect() as connection:
        value = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one_or_none()
    return str(value) if value is not None else None


def main() -> int:
    try:
        settings = Settings()
    except ValidationError as error:
        print(f"配置检查失败：{format_config_error(error)}", file=sys.stderr)
        return 1

    settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    upgrade_database(settings.database_url)
    print(f"数据库迁移完成：{head_revision()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
