from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from app.database.migrate import upgrade_database

ROOT = Path(__file__).resolve().parents[2]


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def _wait_json(url: str, timeout: float = 20.0) -> httpx.Response:
    deadline = time.monotonic() + timeout
    with httpx.Client(timeout=2.0, trust_env=False) as client:
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                response = client.get(url)
                if response.status_code == 200:
                    return response
            except httpx.HTTPError as error:
                last_error = error
            time.sleep(0.25)
    raise AssertionError(f"等待 {url} 超时：{last_error}")


@contextmanager
def _running_dev_servers(tmp_path: Path) -> Iterator[None]:
    database_path = tmp_path / "dev-proxy.db"
    upgrade_database(f"sqlite:///{database_path.as_posix()}")
    env = os.environ.copy()
    env["RAILMIND_DATABASE_URL"] = f"sqlite:///{database_path.as_posix()}"
    env["RAILMIND_FRONTEND_DIST"] = str(tmp_path / "dist")
    env["RAILMIND_NLP_MODEL_DIR"] = str(tmp_path / "missing" / "nlp")
    env["RAILMIND_KNOWLEDGE_INDEX_DIR"] = str(tmp_path / "missing" / "knowledge")
    env["RAILMIND_SPEECH_MODEL_DIR"] = str(tmp_path / "missing" / "speech")
    for key in ("RAILMIND_HOST", "RAILMIND_PORT"):
        env.pop(key, None)
    # 显式空值覆盖仓库根目录本地 .env，避免测试依赖个人配置。
    env["DEEPSEEK_API_KEY"] = ""
    for key in (
        "RAILWAY_API_KEY",
        "RAILWAY_JISU_APPKEY",
        "JISU_API_KEY",
        "JISU_APPKEY",
    ):
        env[key] = ""

    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if npm is None:
        raise AssertionError("未找到 npm，无法验证 Vite 开发代理")
    if not (ROOT / "frontend" / "node_modules").is_dir():
        raise AssertionError("未安装前端依赖，请先运行 scripts/setup.ps1 或 npm ci")

    backend = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
            "--workers",
            "1",
        ],
        cwd=ROOT / "backend",
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    vite: subprocess.Popen[bytes] | None = None
    try:
        _wait_json("http://127.0.0.1:8000/api/health")
        shell = os.environ.get("COMSPEC", "cmd.exe")
        vite = subprocess.Popen(
            [shell, "/c", npm, "run", "dev"],
            cwd=ROOT / "frontend",
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _wait_json("http://127.0.0.1:5173/api/health")
        yield
    finally:
        if vite is not None:
            _kill_tree(vite)
        _kill_tree(backend)


def test_vite_dev_server_proxies_api_to_backend_on_default_ports(tmp_path: Path) -> None:
    with _running_dev_servers(tmp_path):
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            health = client.get("http://127.0.0.1:5173/api/health")
            missing = client.get("http://127.0.0.1:5173/api/not-a-real-endpoint")

    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "DEGRADED"
    assert body["checks"]["migrations"] == "OK"
    assert set(body["missing_capabilities"]) == {
        "deepseek",
        "railway_query",
        "nlp_model",
        "knowledge_index",
        "speech",
    }

    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/json")
    assert missing.json()["error"]["code"] == "NOT_FOUND"
