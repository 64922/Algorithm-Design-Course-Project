from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.api.audio import router as audio_router
from app.api.branching import router as branching_router
from app.api.conversations import router as conversations_router
from app.api.health import router as health_router
from app.api.knowledge import router as knowledge_router
from app.api.laboratory import router as laboratory_router
from app.api.orders import router as orders_router
from app.api.passengers import router as passengers_router
from app.api.runs import router as runs_router
from app.api.trip_management import router as trip_management_router
from app.api.trips import router as trips_router

api_router = APIRouter(prefix="/api")
api_router.include_router(health_router)
api_router.include_router(audio_router)
api_router.include_router(branching_router)
api_router.include_router(conversations_router)
api_router.include_router(knowledge_router)
api_router.include_router(laboratory_router)
api_router.include_router(orders_router)
api_router.include_router(passengers_router)
api_router.include_router(runs_router)
api_router.include_router(trip_management_router)
api_router.include_router(trips_router)


@api_router.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
async def api_not_found(path: str) -> None:
    raise HTTPException(status_code=404, detail="接口不存在")
