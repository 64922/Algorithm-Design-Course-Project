from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.database.migrate import upgrade_database
from app.main import create_app


def _build_frontend_dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html><body><div id=\"root\">RailMind 正式入口</div></body></html>",
        encoding="utf-8",
    )
    (dist / "RailMind.html").write_text(
        "<!doctype html><html><body>RailMind 正式入口副本</body></html>",
        encoding="utf-8",
    )
    (dist / "assets" / "app.js").write_text("console.log('railmind');", encoding="utf-8")
    return dist


def test_production_frontend_is_served_same_origin_by_fastapi(settings: Settings) -> None:
    settings.frontend_dist = _build_frontend_dist(settings.frontend_dist.parent)
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        root = client.get("/")
        entry = client.get("/RailMind.html")
        deep_route = client.get("/trips/123")
        static_asset = client.get("/assets/app.js")
        missing_asset = client.get("/assets/missing.js")

    assert root.status_code == 200
    assert "RailMind 正式入口" in root.text
    assert root.headers["content-type"].startswith("text/html")

    assert entry.status_code == 200
    assert "RailMind 正式入口副本" in entry.text

    assert deep_route.status_code == 200
    assert "RailMind 正式入口" in deep_route.text

    assert static_asset.status_code == 200
    assert "console.log" in static_asset.text

    assert missing_asset.status_code == 404
    assert missing_asset.headers["content-type"].startswith("application/json")
    assert missing_asset.json()["error"]["code"] == "NOT_FOUND"


def test_production_frontend_rejects_review_demo_pages_even_when_built(
    settings: Settings,
) -> None:
    dist = _build_frontend_dist(settings.frontend_dist.parent)
    review_pages = [
        "Chat-1.html",
        "Chat-6.html",
        "Plan-2.html",
        "Compare-C.html",
        "Trips-A.html",
        "Studio-3.html",
        "brand-review.html",
        "Q97.html",
    ]
    for page in review_pages:
        (dist / page).write_text("<!doctype html><body>评审控件</body>", encoding="utf-8")
    settings.frontend_dist = dist
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        responses = {page: client.get("/" + page) for page in review_pages}
        root = client.get("/")
        entry = client.get("/RailMind.html")
        index_entry = client.get("/index.html")
        static_asset = client.get("/assets/app.js")
        deep_route = client.get("/trips/123")

    for page, response in responses.items():
        assert response.status_code == 404, page
        assert response.headers["content-type"].startswith("application/json"), page
        assert "评审控件" not in response.text, page
        assert response.json()["error"]["code"] == "NOT_FOUND", page

    assert root.status_code == 200 and "RailMind 正式入口" in root.text
    assert entry.status_code == 200 and "RailMind 正式入口副本" in entry.text
    assert index_entry.status_code == 200 and "RailMind 正式入口" in index_entry.text
    assert static_asset.status_code == 200 and "console.log" in static_asset.text
    assert deep_route.status_code == 200 and "RailMind 正式入口" in deep_route.text


def test_api_errors_are_not_swallowed_by_frontend_route_fallback(settings: Settings) -> None:
    settings.frontend_dist = _build_frontend_dist(settings.frontend_dist.parent)
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        missing_get = client.get("/api/not-a-real-endpoint")
        missing_post = client.post("/api/not-a-real-endpoint", json={"title": "test"})
        health = client.get("/api/health")
        root = client.get("/")

    for response in (missing_get, missing_post):
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")
        assert "RailMind 正式入口" not in response.text
        error = response.json()["error"]
        assert error["code"] == "NOT_FOUND"
        assert error["message"]
        assert error["retryable"] is False
        assert error["request_id"]

    assert health.status_code == 200
    assert health.headers["content-type"].startswith("application/json")
    assert health.json()["status"] == "DEGRADED"

    assert root.status_code == 200
    assert "RailMind 正式入口" in root.text


def test_request_id_header_is_propagated_on_api_errors(settings: Settings) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/api/missing", headers={"X-Request-ID": "req-test-42"})

    assert response.status_code == 404
    assert response.json()["error"]["request_id"] == "req-test-42"
    assert response.headers["x-request-id"] == "req-test-42"


def test_missing_frontend_build_returns_json_error_not_html_or_path(
    settings: Settings,
) -> None:
    upgrade_database(settings.database_url)
    app = create_app(settings)

    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "NOT_FOUND"
    assert "npm run build" in response.json()["error"]["message"]
    assert str(settings.frontend_dist) not in response.text
