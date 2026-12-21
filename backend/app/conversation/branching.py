"""对话分支与回答版本的纯结构模型与树操作。

复用 `conversation_states.focus` 的保留键保存版本树，消息正文、反馈与执行
仍保存在既有 `messages` 与 `agent_runs` 表，不新增数据库表或列。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

BRANCH_FOCUS_KEY = "conversation_branches"
WRITE_GUARD_FOCUS_KEY = "write_guarded_run_ids"
MAX_WRITE_GUARD_IDS = 128
MAX_CANVAS_SNAPSHOT_CHARS = 65536
BranchOrigin = Literal["message", "edit", "regenerate", "retry"]


class BranchVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    user_message_id: uuid.UUID
    run_id: uuid.UUID | None = None
    assistant_message_id: uuid.UUID | None = None
    origin: BranchOrigin = "message"
    canvas: dict[str, Any] | None = None
    followups: list[BranchGroup] = Field(default_factory=list)


class BranchGroup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    active: int = Field(default=0, ge=0)
    versions: list[BranchVersion] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_active(self) -> BranchGroup:
        if self.active >= len(self.versions):
            raise ValueError("分支版本活动位置越界")
        version_ids = [version.id for version in self.versions]
        message_ids = [version.user_message_id for version in self.versions]
        if len(set(version_ids)) != len(version_ids):
            raise ValueError("分支版本 ID 不得重复")
        if len(set(message_ids)) != len(message_ids):
            raise ValueError("分支版本消息 ID 不得重复")
        return self


class BranchLayout(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_version: Literal[1] = Field(default=1, alias="schema")
    roots: list[BranchGroup] = Field(default_factory=list)


BranchVersion.model_rebuild()
BranchGroup.model_rebuild()


def load_branch_layout(focus: object) -> BranchLayout | None:
    if not isinstance(focus, dict):
        return None
    raw = focus.get(BRANCH_FOCUS_KEY)
    if raw is None:
        return None
    try:
        return BranchLayout.model_validate(raw)
    except ValidationError:
        return None


def store_branch_layout(focus: dict[str, Any], layout: BranchLayout) -> dict[str, Any]:
    updated = dict(focus)
    updated[BRANCH_FOCUS_KEY] = layout.model_dump(mode="json", by_alias=True)
    return updated


def validate_canvas_snapshot(canvas: object) -> dict[str, Any] | None:
    if canvas is None:
        return None
    if not isinstance(canvas, dict):
        raise ValueError("画布快照必须是 JSON 对象")
    try:
        encoded = json.dumps(
            canvas, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
    except (TypeError, ValueError) as error:
        raise ValueError("画布快照必须是可序列化的 JSON 对象") from error
    if len(encoded) > MAX_CANVAS_SNAPSHOT_CHARS:
        raise ValueError("画布快照过大")
    return canvas


def iter_active_turns(layout: BranchLayout) -> Iterator[tuple[BranchGroup, BranchVersion]]:
    def walk(groups: list[BranchGroup]) -> Iterator[tuple[BranchGroup, BranchVersion]]:
        for group in groups:
            version = group.versions[group.active]
            yield group, version
            yield from walk(version.followups)

    yield from walk(layout.roots)


def find_active_turn(
    layout: BranchLayout, user_message_id: uuid.UUID
) -> tuple[BranchGroup, BranchVersion] | None:
    for group, version in iter_active_turns(layout):
        if version.user_message_id == user_message_id:
            return group, version
    return None


def find_version_by_user_message(
    layout: BranchLayout, user_message_id: uuid.UUID
) -> tuple[BranchGroup, int, BranchVersion] | None:
    def search(
        groups: list[BranchGroup]
    ) -> tuple[BranchGroup, int, BranchVersion] | None:
        for group in groups:
            for index, version in enumerate(group.versions):
                if version.user_message_id == user_message_id:
                    return group, index, version
                found = search(version.followups)
                if found is not None:
                    return found
        return None

    return search(layout.roots)


def find_version_path(
    layout: BranchLayout,
    *,
    run_id: uuid.UUID | None = None,
    user_message_id: uuid.UUID | None = None,
) -> list[BranchVersion] | None:
    def search(
        groups: list[BranchGroup], ancestors: list[BranchVersion]
    ) -> list[BranchVersion] | None:
        for group in groups:
            for version in group.versions:
                path = [*ancestors, version]
                if run_id is not None and version.run_id == run_id:
                    return path
                if (
                    run_id is None
                    and user_message_id is not None
                    and version.user_message_id == user_message_id
                ):
                    return path
                found = search(version.followups, path)
                if found is not None:
                    return found
        return None

    return search(layout.roots, [])


def append_followup(layout: BranchLayout, group: BranchGroup) -> None:
    active = list(iter_active_turns(layout))
    if not active:
        layout.roots.append(group)
        return
    _parent_group, last_version = active[-1]
    last_version.followups.append(group)


def write_guard_run_ids(focus: object) -> set[str]:
    if not isinstance(focus, dict):
        return set()
    raw = focus.get(WRITE_GUARD_FOCUS_KEY)
    if not isinstance(raw, list):
        return set()
    return {item for item in raw if isinstance(item, str)}


__all__ = [
    "BRANCH_FOCUS_KEY",
    "MAX_CANVAS_SNAPSHOT_CHARS",
    "MAX_WRITE_GUARD_IDS",
    "WRITE_GUARD_FOCUS_KEY",
    "BranchGroup",
    "BranchLayout",
    "BranchOrigin",
    "BranchVersion",
    "append_followup",
    "find_active_turn",
    "find_version_by_user_message",
    "find_version_path",
    "iter_active_turns",
    "load_branch_layout",
    "store_branch_layout",
    "validate_canvas_snapshot",
    "write_guard_run_ids",
]
