from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

from app.core.config import Settings
from app.database.migrate import upgrade_database

BACKEND = Path(__file__).resolve().parents[1]


def _environment(database_url: str) -> dict[str, str]:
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
    env["RAILMIND_DATABASE_URL"] = database_url
    env["DEEPSEEK_API_KEY"] = ""
    env["RAILWAY_API_KEY"] = ""
    return env


def _run_seed(
    database_url: str, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "app.railway.seed", *args],
        cwd=BACKEND,
        env=_environment(database_url),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


def test_seed_cli_is_repeatable_and_preserves_modified_inventory(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    first = _run_seed(
        settings.database_url,
        "--start-date",
        "2026-12-20",
        "--end-date",
        "2026-12-27",
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert "新增站点 32" in first.stdout
    assert "新增车次 0" not in first.stdout
    assert "新增库存 0" not in first.stdout
    assert "（已有 0）" in first.stdout

    database_path = settings.sqlite_path
    with sqlite3.connect(database_path) as connection:
        station_count = connection.execute("SELECT COUNT(*) FROM stations").fetchone()[0]
        service_count = connection.execute(
            "SELECT COUNT(*) FROM simulated_services"
        ).fetchone()[0]
        inventory_count = connection.execute(
            "SELECT COUNT(*) FROM simulated_inventory"
        ).fetchone()[0]
        connection.execute(
            "UPDATE simulated_inventory SET remaining = 9 "
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 2 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        )
        connection.commit()
    assert station_count == 32
    assert service_count > 0
    assert inventory_count > 0

    second = _run_seed(
        settings.database_url,
        "--start",
        "2026-12-20",
        "--end",
        "2026-12-27",
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "新增站点 0" in second.stdout
    assert "新增车次 0" in second.stdout
    assert "新增库存 0" in second.stdout

    with sqlite3.connect(database_path) as connection:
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
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 9 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        ).fetchone()[0]
        still_two = connection.execute(
            "SELECT COUNT(*) FROM simulated_inventory "
            "WHERE seat_type = 'SECOND_CLASS' AND remaining = 2 "
            "AND service_id IN (SELECT id FROM simulated_services WHERE train_number = 'G2368')"
        ).fetchone()[0]
    assert preserved > 0
    assert still_two == 0


def test_seed_cli_fails_cleanly_when_database_is_not_migrated(settings: Settings) -> None:
    result = _run_seed(settings.database_url)
    assert result.returncode == 1
    assert "模拟铁路数据初始化失败" in result.stderr
    assert str(settings.sqlite_path) not in result.stderr
    assert "Traceback" not in result.stderr


def test_seed_cli_rejects_invalid_date_range(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    result = _run_seed(
        settings.database_url,
        "--start-date",
        "2026-12-27",
        "--end-date",
        "2026-12-20",
    )
    assert result.returncode == 1
    assert "start_date 不能晚于 end_date" in result.stderr
