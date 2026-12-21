"""RunManager ????????????? manager ???????????"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.agent import repository
from app.agent.events import RunEvent, make_event
from app.agent.manager_lifecycle import (
    cancel_run,
    shutdown_runs,
    subscribe_run,
    unsubscribe_run,
)
from app.agent.state import RunGone, RunState, Subscription
from app.database.session import Database

logger = logging.getLogger("railmind")


class ManagerRuntimeMixin:
    database: Database
    cancel_grace_seconds: float
    max_events: int
    _states: dict[uuid.UUID, RunState]
    _shutting_down: bool

    async def _execute(self, run_id: uuid.UUID) -> None:
        raise NotImplementedError

    def recover_startup(self) -> int:
        try:
            return repository.recover_interrupted_runs(self.database)
        except SQLAlchemyError as error:
            logger.warning("启动执行恢复跳过 error=%s", type(error).__name__)
            return 0

    def start(self, run_id: uuid.UUID) -> None:
        if self._shutting_down:
            return
        existing = self._states.get(run_id)
        if existing is not None:
            return
        record = repository.get_run_record(self.database, run_id)
        if record is None or record.status != "PENDING":
            return
        state = RunState(run_id, self.max_events)
        self._states[run_id] = state
        state.task = asyncio.create_task(
            self._execute(run_id),
            name=f"railmind-run-{run_id}",
        )

    def subscribe(self, run_id: uuid.UUID, after_sequence: int) -> Subscription | None:
        return subscribe_run(self._states, self.database, run_id, after_sequence)

    def unsubscribe(self, run_id: uuid.UUID, subscription: Subscription) -> None:
        unsubscribe_run(self._states, run_id, subscription)

    async def cancel(self, run_id: uuid.UUID) -> str | None:
        return await cancel_run(
            self.database, self._states, self.cancel_grace_seconds, run_id
        )

    async def shutdown(self) -> None:
        self._shutting_down = True
        await shutdown_runs(self._states)

    def _state(self, run_id: uuid.UUID) -> RunState:
        state = self._states.get(run_id)
        if state is None:
            raise RunGone()
        return state

    def _abandon(self, state: RunState) -> None:
        state.done = True
        state.task = None

    def _emit(self, run_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> RunEvent:
        state = self._state(run_id)
        sequence = state.last_sequence + 1
        if not repository.update_last_sequence(self.database, run_id, sequence):
            state.done = True
            raise RunGone()
        event = make_event(run_id, sequence, event_type, payload)
        state.append(event)
        return event

    def _emit_terminal(
        self,
        run_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        *,
        status: str,
        error_code: str | None,
        token_usage: dict[str, object] | None,
    ) -> RunEvent:
        state = self._state(run_id)
        sequence = state.last_sequence + 1
        if not repository.finalize_run(
            self.database,
            run_id,
            status=status,
            error_code=error_code,
            token_usage=token_usage,
            last_sequence=sequence,
        ):
            state.done = True
            raise RunGone()
        event = make_event(run_id, sequence, event_type, payload)
        state.append(event)
        return event


__all__ = ["ManagerRuntimeMixin"]
