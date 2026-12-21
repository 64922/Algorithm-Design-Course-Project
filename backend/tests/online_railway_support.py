"""W08 #14 在线铁路测试夹具：脱敏响应回放、临时数据库与受控在线客户端。"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.database.session import Database
from app.railway.online_client import JisuOnlineClient
from app.railway.seed import seed_simulated_railway

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "railway"
FIXED_NOW = datetime(2026, 12, 20, 2, 0, tzinfo=UTC)
LATER_NOW = datetime(2026, 12, 20, 2, 15, tzinfo=UTC)
FAKE_APPKEY = "unit-test-secret-appkey-9271"
FAKE_BASE_URL = "https://jisu.test.local"


def load_fixture(name: str) -> dict[str, Any]:
    return dict(json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8")))


def error_payload(case: str) -> dict[str, Any]:
    return dict(load_fixture("jisu_error_responses.json")["cases"][case])


def ticket_live_payload() -> dict[str, Any]:
    return load_fixture("jisu_ticket_live_derived_sample.json")


def line_live_payload() -> dict[str, Any]:
    return load_fixture("jisu_line_live_derived_sample.json")


def make_ticket_payload(
    records: list[dict[str, Any]], *, date_text: str = "2026-12-25"
) -> dict[str, Any]:
    return {
        "status": 0,
        "msg": "ok",
        "result": {
            "start": "武汉",
            "end": "上海",
            "date": date_text,
            "list": records,
        },
    }


def make_line_payload(stops: list[dict[str, Any]], *, trainno: str = "G2368") -> dict[str, Any]:
    return {
        "status": 0,
        "msg": "ok",
        "result": {"trainno": trainno, "type": "G", "list": stops},
    }


def g2368_record() -> dict[str, Any]:
    return dict(ticket_live_payload()["result"]["list"][0])


def make_online_settings(
    tmp_path: Path,
    database_url: str,
    *,
    railway_api_key: str | None = FAKE_APPKEY,
    **overrides: Any,
) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "database_url": database_url,
        "frontend_dist": tmp_path / "dist",
        "nlp_model_dir": tmp_path / "artifacts" / "nlp",
        "knowledge_index_dir": tmp_path / "artifacts" / "knowledge",
        "speech_model_dir": tmp_path / "artifacts" / "speech",
        "deepseek_api_key": None,
        "railway_api_key": railway_api_key,
        "railway_jisu_base_url": FAKE_BASE_URL,
    }
    values.update(overrides)
    return Settings(**values)


def seeded_database(settings: Settings) -> Database:
    upgrade_database(settings.database_url)
    database = Database(settings)
    with database.session() as session:
        seed_simulated_railway(
            session,
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 27),
        )
    return database


def make_client(
    handler: Any,
    *,
    appkey: str = FAKE_APPKEY,
    timeout_seconds: float = 1.0,
    max_response_bytes: int | None = None,
) -> JisuOnlineClient:
    transport = httpx.MockTransport(handler)
    kwargs: dict[str, Any] = {
        "appkey": appkey,
        "base_url": FAKE_BASE_URL,
        "timeout_seconds": timeout_seconds,
        "transport": transport,
    }
    if max_response_bytes is not None:
        kwargs["max_response_bytes"] = max_response_bytes
    return JisuOnlineClient(**kwargs)


class RecordingTransport:
    """记录请求方法、URL 与参数的可复用 MockTransport 处理器。"""

    def __init__(self, responder: Any) -> None:
        self.responder = responder
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responder(request)


__all__ = [
    "FAKE_APPKEY",
    "FAKE_BASE_URL",
    "FIXED_NOW",
    "FIXTURES_DIR",
    "LATER_NOW",
    "RecordingTransport",
    "error_payload",
    "g2368_record",
    "line_live_payload",
    "load_fixture",
    "make_client",
    "make_line_payload",
    "make_online_settings",
    "make_ticket_payload",
    "seeded_database",
    "ticket_live_payload",
]
