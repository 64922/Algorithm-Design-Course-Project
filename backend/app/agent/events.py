from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.core.time import to_utc, utc_now

TERMINAL_EVENT_TYPES = frozenset({"run.completed", "run.failed", "run.cancelled"})


@dataclass(frozen=True)
class RunEvent:
    event_id: str
    run_id: uuid.UUID
    sequence: int
    type: str
    timestamp: datetime
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "run_id": str(self.run_id),
            "sequence": self.sequence,
            "type": self.type,
            "timestamp": to_utc(self.timestamp).isoformat(),
            "payload": self.payload,
        }


def make_event(
    run_id: uuid.UUID,
    sequence: int,
    event_type: str,
    payload: dict[str, Any],
    timestamp: datetime | None = None,
) -> RunEvent:
    return RunEvent(
        event_id=f"{run_id}:{sequence}",
        run_id=run_id,
        sequence=sequence,
        type=event_type,
        timestamp=timestamp or utc_now(),
        payload=payload,
    )
