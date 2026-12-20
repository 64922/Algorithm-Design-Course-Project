"""执行生命周期辅助：订阅、取消与关闭，避免管理器职责膨胀。"""

from __future__ import annotations

import asyncio
import uuid

from app.agent import repository
from app.agent.events import RunEvent
from app.agent.state import ResyncNotice, RunState, Subscription
from app.database.session import Database


def status_for(database: Database, state: RunState) -> str:
    if state.done and state.terminal_status is not None:
        return state.terminal_status
    record = repository.get_run_record(database, state.run_id)
    return record.status if record is not None else "UNKNOWN"


def subscribe_run(
    states: dict[uuid.UUID, RunState],
    database: Database,
    run_id: uuid.UUID,
    after_sequence: int,
) -> Subscription | None:
    state = states.get(run_id)
    if state is None:
        return None
    if after_sequence > state.last_sequence:
        notice = ResyncNotice(
            run_id=run_id,
            last_sequence=state.last_sequence,
            status=status_for(database, state),
            reason="invalid_cursor",
        )
        return Subscription(
            run_id=run_id,
            queue=asyncio.Queue(),
            replay=[],
            done=True,
            resync=notice,
        )
    oldest = state.first_sequence()
    if oldest is not None and after_sequence + 1 < oldest:
        notice = ResyncNotice(
            run_id=run_id,
            last_sequence=state.last_sequence,
            status=status_for(database, state),
            reason="buffer_overflow",
        )
        return Subscription(
            run_id=run_id,
            queue=asyncio.Queue(),
            replay=[],
            done=True,
            resync=notice,
        )
    replay = [event for event in state.events if event.sequence > after_sequence]
    queue: asyncio.Queue[RunEvent] = asyncio.Queue()
    state.subscribers.add(queue)
    return Subscription(
        run_id=run_id,
        queue=queue,
        replay=replay,
        done=state.done,
    )


def unsubscribe_run(
    states: dict[uuid.UUID, RunState],
    run_id: uuid.UUID,
    subscription: Subscription,
) -> None:
    state = states.get(run_id)
    if state is not None:
        state.subscribers.discard(subscription.queue)


async def cancel_run(
    database: Database,
    states: dict[uuid.UUID, RunState],
    cancel_grace_seconds: float,
    run_id: uuid.UUID,
) -> str | None:
    record = repository.get_run_record(database, run_id)
    if record is None:
        return None
    if record.status in repository.TERMINAL_STATUSES:
        return record.status
    state = states.get(run_id)
    if state is None:
        repository.finalize_run(
            database,
            run_id,
            status="CANCELLED",
            error_code=None,
            token_usage=record.token_usage,
            last_sequence=record.last_sequence,
        )
        return "CANCELLED"
    if state.done:
        updated = repository.get_run_record(database, run_id)
        return updated.status if updated is not None else "CANCELLED"
    state.cancel_event.set()
    task = state.task
    if task is not None and task is not asyncio.current_task():
        try:
            await asyncio.wait_for(
                asyncio.shield(task), timeout=cancel_grace_seconds
            )
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        except asyncio.CancelledError:
            pass
    updated = repository.get_run_record(database, run_id)
    return updated.status if updated is not None else None


async def shutdown_runs(
    states: dict[uuid.UUID, RunState],
    *,
    timeout: float = 3.0,
) -> None:
    tasks: list[asyncio.Task[None]] = []
    for state in list(states.values()):
        state.cancel_event.set()
        if state.task is not None:
            tasks.append(state.task)
    if not tasks:
        return
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=timeout,
        )
    except TimeoutError:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "cancel_run",
    "shutdown_runs",
    "status_for",
    "subscribe_run",
    "unsubscribe_run",
]
