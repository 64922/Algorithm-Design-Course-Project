from __future__ import annotations

import asyncio
import uuid
from collections import deque
from dataclasses import dataclass

from app.agent.events import TERMINAL_EVENT_TYPES, RunEvent
from app.core.time import utc_now


class RunGone(Exception):
    """执行记录或其会话已被删除，后台任务安静停止。"""


@dataclass(frozen=True)
class ResyncNotice:
    run_id: uuid.UUID
    last_sequence: int
    status: str
    reason: str

    def to_event(self) -> RunEvent:
        return RunEvent(
            event_id=f"{self.run_id}:{self.last_sequence}:resync",
            run_id=self.run_id,
            sequence=self.last_sequence,
            type="resync.required",
            timestamp=utc_now(),
            payload={
                "reason": self.reason,
                "last_sequence": self.last_sequence,
                "status": self.status,
            },
        )


@dataclass
class Subscription:
    run_id: uuid.UUID
    queue: asyncio.Queue[RunEvent]
    replay: list[RunEvent]
    done: bool
    resync: ResyncNotice | None = None


class RunState:
    def __init__(self, run_id: uuid.UUID, max_events: int) -> None:
        self.run_id = run_id
        self.events: deque[RunEvent] = deque(maxlen=max_events)
        self.last_sequence = 0
        self.done = False
        self.terminal_status: str | None = None
        self.cancel_event = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.subscribers: set[asyncio.Queue[RunEvent]] = set()

    def first_sequence(self) -> int | None:
        return self.events[0].sequence if self.events else None

    def append(self, event: RunEvent) -> None:
        self.last_sequence = event.sequence
        self.events.append(event)
        if event.type in TERMINAL_EVENT_TYPES:
            self.done = True
            status = event.payload.get("status")
            self.terminal_status = status if isinstance(status, str) else None
        for queue in list(self.subscribers):
            queue.put_nowait(event)
