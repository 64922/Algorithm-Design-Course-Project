from __future__ import annotations

import uuid
from typing import cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.database.session import Database
from app.trips import service as passenger_service
from app.trips.errors import PassengerNotFound, PassengerValidationError
from app.trips.schemas import PassengerRecord, PassengerUpdate

router = APIRouter(tags=["passengers"])


class PassengerResponse(BaseModel):
    id: uuid.UUID
    display_name: str
    position: int


class PassengerListResponse(BaseModel):
    items: list[PassengerResponse]


def _database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def _payload(record: PassengerRecord) -> PassengerResponse:
    return PassengerResponse(
        id=record.id,
        display_name=record.display_name,
        position=record.position,
    )


@router.get(
    "/passengers",
    response_model=PassengerListResponse,
    summary="列出模拟乘车人",
)
def list_passengers(request: Request) -> PassengerListResponse:
    database = _database(request)
    with database.session() as session:
        records = passenger_service.list_passengers(session)
        return PassengerListResponse(items=[_payload(record) for record in records])


@router.patch(
    "/passengers/{passenger_id}",
    response_model=PassengerResponse,
    summary="修改模拟乘车人显示名",
)
def rename_passenger(
    request: Request,
    passenger_id: uuid.UUID,
    payload: PassengerUpdate,
) -> PassengerResponse:
    database = _database(request)
    try:
        with database.session() as session:
            record = passenger_service.rename_passenger(
                session, passenger_id, payload.display_name
            )
            return _payload(record)
    except PassengerNotFound as error:
        raise HTTPException(status_code=404, detail="乘车人不存在") from error
    except PassengerValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
