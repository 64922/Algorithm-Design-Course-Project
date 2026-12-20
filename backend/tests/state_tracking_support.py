from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.conversation.display_refs import DisplayItem, create_display_collection

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def make_collection(
    *,
    result_set_id: str = "result-1",
    version: int = 1,
    kind: str = "CANDIDATE",
    expires_at: datetime | None = None,
    stale: bool = False,
    items: list[tuple[str, dict[str, Any]]] | None = None,
):
    raw_items = items or [
        ("C1", {"train_number": "G1001", "arrival_at": "2026-12-21T09:00:00+08:00"}),
        ("C2", {"train_number": "G1003", "arrival_at": "2026-12-21T10:30:00+08:00"}),
        ("C3", {"train_number": "G1005", "arrival_at": "2026-12-21T12:00:00+08:00"}),
    ]
    return create_display_collection(
        result_set_id,
        [
            DisplayItem(position=index + 1, stable_id=stable_id, kind=kind, fields=fields)
            for index, (stable_id, fields) in enumerate(raw_items)
        ],
        display_version=version,
        queried_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
        expires_at=expires_at,
        stale=stale,
    )
