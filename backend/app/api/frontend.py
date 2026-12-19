from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from app.core.config import Settings


def register_frontend(app: FastAPI, settings: Settings) -> None:
    """正式运行由同源 FastAPI 提供生产前端；/api 路由已先注册，不会被此回退吞掉。"""

    dist = settings.frontend_dist.resolve()
    index = dist / "index.html"

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    def serve_frontend(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="接口不存在")
        if not index.is_file():
            raise HTTPException(status_code=404, detail="前端构建不存在，请先运行 npm run build")
        if full_path:
            candidate = (dist / full_path).resolve()
            if candidate.is_relative_to(dist) and candidate.is_file():
                return FileResponse(candidate)
            if Path(full_path).suffix:
                raise HTTPException(status_code=404, detail="静态资源不存在")
        return FileResponse(index, media_type="text/html")
