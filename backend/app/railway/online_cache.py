"""在线候选查询上下文的进程内有界 LRU+TTL 缓存（线程安全，可注入时钟）。

仅保存内存态候选查询上下文，供详情（调 line）与余票刷新（重调 ticket）使用；
进程重启或缓存过期后需重新查询，不跨进程持久化，也不伪造缓存结果。
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Generic, TypeVar

from app.core.time import to_utc, utc_now
from app.railway.schemas import Train

T = TypeVar("T")

DEFAULT_CACHE_MAX_ENTRIES = 256
DEFAULT_CACHE_TTL_SECONDS = 1800


@dataclass(frozen=True)
class CachedCandidate:
    """一个在线候选的原始查询上下文与标准化快照。"""

    candidate_id: str
    train: Train
    query_start: str
    query_end: str
    query_date: str
    passenger_count: int
    identity: dict[str, str]


class CandidateCache(Generic[T]):
    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if max_entries < 1:
            raise ValueError("缓存容量必须大于 0")
        if ttl_seconds <= 0:
            raise ValueError("缓存有效期必须大于 0")
        self._max_entries = max_entries
        self._ttl = timedelta(seconds=ttl_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, tuple[datetime, T]] = OrderedDict()

    def _now(self) -> datetime:
        return to_utc(self._clock())

    def get(self, key: str) -> T | None:
        now = self._now()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stored_at, value = entry
            if now - stored_at > self._ttl:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return value

    def put(self, key: str, value: T) -> None:
        now = self._now()
        with self._lock:
            if key in self._entries:
                self._entries.pop(key)
            self._entries[key] = (now, value)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


__all__ = [
    "DEFAULT_CACHE_MAX_ENTRIES",
    "DEFAULT_CACHE_TTL_SECONDS",
    "CachedCandidate",
    "CandidateCache",
]
