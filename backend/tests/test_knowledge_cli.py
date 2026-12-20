from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.core.config import Settings
from app.database.migrate import upgrade_database

BACKEND = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
FIXED_SOURCE = ROOT / "data" / "knowledge"
ENV_KEYS = (
    "RAILMIND_HOST",
    "RAILMIND_PORT",
    "RAILMIND_APP_MODE",
    "RAILMIND_FRONTEND_DIST",
    "RAILMIND_NLP_MODEL_DIR",
    "RAILMIND_KNOWLEDGE_INDEX_DIR",
    "RAILMIND_SPEECH_MODEL_DIR",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_MODEL",
    "RAILWAY_API_KEY",
    "RAILMIND_DATABASE_URL",
)


def _environment(settings: Settings) -> dict[str, str]:
    env = os.environ.copy()
    for key in ENV_KEYS:
        env.pop(key, None)
    env["RAILMIND_DATABASE_URL"] = settings.database_url
    env["DEEPSEEK_API_KEY"] = ""
    env["RAILWAY_API_KEY"] = ""
    return env


def _run_module(settings: Settings, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "app.rag.import_knowledge", *args],
        cwd=BACKEND,
        env=_environment(settings),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def test_import_cli_is_repeatable_and_reports_conflict_nonzero(
    settings: Settings, tmp_path: Path
) -> None:
    upgrade_database(settings.database_url)
    first = _run_module(settings)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "新增文档 8" in first.stdout
    assert "新增片段 68" in first.stdout

    second = _run_module(settings)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "新增文档 0" in second.stdout
    assert "已有文档 8" in second.stdout
    assert "已有片段 68" in second.stdout

    modified = tmp_path / "modified-knowledge"
    shutil.copytree(FIXED_SOURCE, modified)
    student_file = modified / "documents" / "student.json"
    original_text = student_file.read_text(encoding="utf-8")
    student_file.write_text(
        original_text.replace("新生如何通过线上购买学生票？", "同版本被篡改的问题？", 1),
        encoding="utf-8",
    )
    conflict = _run_module(settings, "--source-dir", str(modified))
    assert conflict.returncode == 1
    assert "版本冲突" in conflict.stdout + conflict.stderr
    assert "Traceback" not in conflict.stderr

    with sqlite3.connect(settings.sqlite_path) as connection:
        docs = connection.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0]
        chunks = connection.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
        content = connection.execute(
            "SELECT content FROM knowledge_chunks "
            "WHERE content LIKE '1. 新生如何通过线上购买学生票？%'"
        ).fetchone()
    assert docs == 8
    assert chunks == 68
    assert content is not None


def test_import_cli_runs_from_repo_root_and_accepts_database_url(
    settings: Settings, tmp_path: Path
) -> None:
    upgrade_database(settings.database_url)
    result = subprocess.run(
        [
            sys.executable,
            str(BACKEND / "app" / "rag" / "import_knowledge.py"),
            "--source-dir",
            str(FIXED_SOURCE),
            "--database-url",
            settings.database_url,
        ],
        cwd=ROOT,
        env=_environment(settings),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "新增文档 8" in result.stdout

    root_module = subprocess.run(
        [
            sys.executable,
            "-m",
            "backend.app.rag.import_knowledge",
            "--source-dir",
            str(FIXED_SOURCE),
        ],
        cwd=ROOT,
        env=_environment(settings),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert root_module.returncode == 0, root_module.stdout + root_module.stderr
    assert "已有文档 8" in root_module.stdout


def test_import_cli_fails_cleanly_when_database_not_migrated_and_missing_source(
    settings: Settings, tmp_path: Path
) -> None:
    not_migrated = _run_module(settings)
    assert not_migrated.returncode == 1
    assert "知识导入失败" in not_migrated.stderr
    assert "Traceback" not in not_migrated.stderr

    upgrade_database(settings.database_url)
    missing = _run_module(settings, "--source-dir", str(tmp_path / "missing"))
    assert missing.returncode == 1
    assert "知识导入失败" in missing.stderr
    assert "Traceback" not in missing.stderr
