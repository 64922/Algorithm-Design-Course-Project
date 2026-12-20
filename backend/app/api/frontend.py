from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response

from app.core.config import Settings

_FORMAL_ENTRIES = frozenset({"", "index.html", "RailMind.html"})
_REVIEW_PAGE_PATTERN = re.compile(
    r"^(?:chat-[1-6]|plan-[1-7]|compare-[abc]|trips-[abc]|studio-[234])\.html$"
)
_REVIEW_EXTRA_PAGES = frozenset({"brand-review.html", "q97.html"})


def _is_review_page(full_path: str) -> bool:
    name = full_path.rsplit("/", 1)[-1].casefold()
    return bool(_REVIEW_PAGE_PATTERN.match(name)) or name in _REVIEW_EXTRA_PAGES


def register_frontend(app: FastAPI, settings: Settings) -> None:
    """正式运行由同一 FastAPI 提供生产前端；api 路由已先注册，不会被此回退吞掉。"""

    dist = settings.frontend_dist.resolve()
    assets = dist / "assets"
    index = dist / "index.html"

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD"],
        include_in_schema=False,
    )
    def serve_frontend(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="接口不存在")
        if _is_review_page(full_path):
            raise HTTPException(status_code=404, detail="演示页面在正式运行中不可用")
        if not index.is_file():
            raise HTTPException(status_code=404, detail="前端构建不存在，请先运行 npm run build")

        if full_path in _FORMAL_ENTRIES:
            target = dist / full_path if full_path else index
            if target.is_file():
                return FileResponse(target, media_type="text/html")
            raise HTTPException(status_code=404, detail="前端正式入口不存在")

        candidate = (dist / full_path).resolve()
        if full_path.startswith("assets/") and candidate.is_relative_to(assets.resolve()):
            if candidate.is_file():
                return FileResponse(candidate)
            raise HTTPException(status_code=404, detail="静态资源不存在")

        if Path(full_path).suffix:
            raise HTTPException(status_code=404, detail="静态资源不存在")
        return FileResponse(index, media_type="text/html")
