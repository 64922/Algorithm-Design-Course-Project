"""票务库存影响条目：退票返还与改签新票扣减共用的严格模型。"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.railway.enums import SeatType


class InventoryRestoration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    restore_count: int = Field(ge=1, le=10)


class ChangeInventoryDeduction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: uuid.UUID
    candidate_id: uuid.UUID
    seat_type: SeatType
    segment_position: int = Field(ge=1, le=4)
    leg_position: int = Field(ge=1, le=2)
    passenger_count: int = Field(ge=1, le=5)


__all__ = ["ChangeInventoryDeduction", "InventoryRestoration"]
