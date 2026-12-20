from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.database.migrate import head_revision

ROOT = Path(__file__).resolve().parents[2]


def _run_powershell(
    script: str,
    *arguments: str,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(ROOT / "scripts" / script),
        *arguments,
    ]
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def _environment_with_database(tmp_path: Path) -> tuple[dict[str, str], Path]:
    database_path = tmp_path / "scripts.db"
    env = os.environ.copy()
    for key in (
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
    ):
        env.pop(key, None)
    env["RAILMIND_DATABASE_URL"] = f"sqlite:///{database_path.as_posix()}"
    env["RAILMIND_NLP_MODEL_DIR"] = str(tmp_path / "missing" / "nlp")
    env["RAILMIND_KNOWLEDGE_INDEX_DIR"] = str(tmp_path / "missing" / "knowledge")
    env["RAILMIND_SPEECH_MODEL_DIR"] = str(tmp_path / "missing" / "speech")
    env["DEEPSEEK_API_KEY"] = ""
    env["RAILWAY_API_KEY"] = ""
    return env, database_path


def test_setup_first_and_repeated_startup_preserve_data_and_start_check_passes(
    tmp_path: Path,
) -> None:
    env, database_path = _environment_with_database(tmp_path)

    first = _run_powershell(
        "setup.ps1", "-SkipInstall", "-SkipFrontend", env=env
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert database_path.exists()

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) "
            "VALUES ('11111111111111111111111111111111', '保留的会话', "
            "'2026-12-20 00:00:00', '2026-12-20 00:00:00')"
        )
        station_count = connection.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
        service_count = connection.execute(
            "SELECT COUNT(*) FROM simulated_services"
        ).fetchone()[0]
        inventory_count = connection.execute(
            "SELECT COUNT(*) FROM simulated_inventory"
        ).fetchone()[0]
        knowledge_document_count = connection.execute(
            "SELECT COUNT(*) FROM knowledge_documents"
        ).fetchone()[0]
        knowledge_chunk_count = connection.execute(
            "SELECT COUNT(*) FROM knowledge_chunks"
        ).fetchone()[0]
        passengers = connection.execute(
            "SELECT position, display_name FROM passengers ORDER BY position"
        ).fetchall()
        assert station_count == 32
        assert service_count > 0
        assert inventory_count > 0
        assert knowledge_document_count == 8
        assert knowledge_chunk_count == 68
        assert passengers == [
            (1, "本人"),
            (2, "小王"),
            (3, "小李"),
            (4, "小张"),
            (5, "小陈"),
        ]
        connection.execute(
            "UPDATE simulated_inventory SET remaining = 7 "
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 2 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        )
        connection.execute(
            "UPDATE knowledge_documents SET title = '保留的知识标题' "
            "WHERE source_url LIKE '%/student.html'"
        )
        connection.execute(
            "UPDATE passengers SET display_name = '保留的小王昵称' WHERE position = 2"
        )
        connection.commit()

    second = _run_powershell(
        "setup.ps1", "-SkipInstall", "-SkipFrontend", env=env
    )
    assert second.returncode == 0, second.stdout + second.stderr

    with sqlite3.connect(database_path) as connection:
        title = connection.execute(
            "SELECT title FROM conversations WHERE id = '11111111111111111111111111111111'"
        ).fetchone()
        revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        assert connection.execute("SELECT COUNT(*) FROM stations").fetchone()[0] == station_count
        assert (
            connection.execute("SELECT COUNT(*) FROM simulated_services").fetchone()[0]
            == service_count
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM simulated_inventory").fetchone()[0]
            == inventory_count
        )
        preserved = connection.execute(
            "SELECT COUNT(*) FROM simulated_inventory "
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 7 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        ).fetchone()[0]
        still_two = connection.execute(
            "SELECT COUNT(*) FROM simulated_inventory "
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 2 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        ).fetchone()[0]
        assert (
            connection.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0]
            == knowledge_document_count
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
            == knowledge_chunk_count
        )
        knowledge_title = connection.execute(
            "SELECT title FROM knowledge_documents WHERE source_url LIKE '%/student.html'"
        ).fetchone()
        passengers = connection.execute(
            "SELECT position, display_name FROM passengers ORDER BY position"
        ).fetchall()
    assert title == ("保留的会话",)
    assert revision == (head_revision(),)
    assert preserved > 0
    assert still_two == 0
    assert knowledge_title == ("保留的知识标题",)
    assert passengers == [
        (1, "本人"),
        (2, "保留的小王昵称"),
        (3, "小李"),
        (4, "小张"),
        (5, "小陈"),
    ]

    start_check = _run_powershell("start.ps1", "-CheckOnly", "-NoBrowser", env=env)
    assert start_check.returncode == 0, start_check.stdout + start_check.stderr


def test_start_and_setup_fail_on_bad_configuration(tmp_path: Path) -> None:
    env, database_path = _environment_with_database(tmp_path)
    env["RAILMIND_HOST"] = "0.0.0.0"

    start = _run_powershell("start.ps1", "-CheckOnly", "-NoBrowser", env=env)
    assert start.returncode != 0
    assert not database_path.exists()

    setup = _run_powershell(
        "setup.ps1", "-SkipInstall", "-SkipFrontend", env=env
    )
    assert setup.returncode != 0


def test_start_fails_before_migration_and_succeeds_after_setup(tmp_path: Path) -> None:
    env, database_path = _environment_with_database(tmp_path)

    before = _run_powershell("start.ps1", "-CheckOnly", "-NoBrowser", env=env)
    assert before.returncode != 0
    assert not database_path.exists()

    setup = _run_powershell(
        "setup.ps1", "-SkipInstall", "-SkipFrontend", env=env
    )
    assert setup.returncode == 0, setup.stdout + setup.stderr

    after = _run_powershell("start.ps1", "-CheckOnly", "-NoBrowser", env=env)
    assert after.returncode == 0, after.stdout + after.stderr


def test_start_fails_when_production_frontend_build_is_missing(tmp_path: Path) -> None:
    env, _database_path = _environment_with_database(tmp_path)
    env["RAILMIND_FRONTEND_DIST"] = str(tmp_path / "missing-dist")
    setup = _run_powershell(
        "setup.ps1", "-SkipInstall", "-SkipFrontend", env=env
    )
    assert setup.returncode == 0, setup.stdout + setup.stderr

    start = _run_powershell("start.ps1", "-CheckOnly", "-NoBrowser", env=env)
    assert start.returncode != 0


def test_health_probe_returns_nonzero_when_service_is_unreachable() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "health_probe.py"),
            "http://127.0.0.1:9/api/health",
            "--timeout",
            "0.6",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
