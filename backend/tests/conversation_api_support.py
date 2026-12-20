from __future__ import annotations

from datetime import datetime, timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select


def _create_conversation(client: TestClient, title: str | None = None) -> dict[str, object]:
    payload = {} if title is None else {"title": title}
    response = client.post("/api/conversations", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)
    return parsed


def _assert_error(
    response: httpx.Response,
    status: int,
    code: str,
    request_id: str | None = None,
) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "retryable", "request_id"}
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    assert any("\u4e00" <= char <= "\u9fff" for char in error["message"])
    assert error["retryable"] is False
    assert isinstance(error["request_id"], str) and error["request_id"]
    if request_id is not None:
        assert error["request_id"] == request_id
    lowered = response.text.lower()
    for forbidden in ("traceback", ".py", "sqlite", "c:\\", "d:\\"):
        assert forbidden not in lowered


def _count(api_app, model: type, **filters: object) -> int:  # type: ignore[no-untyped-def]
    with api_app.state.database.session() as session:
        statement = select(func.count()).select_from(model)
        for column, value in filters.items():
            statement = statement.where(getattr(model, column) == value)
        return int(session.scalar(statement) or 0)
