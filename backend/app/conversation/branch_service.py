"""回答版本、分支视图选择与反馈的应用用例。

持久化只复用既有 `messages`、`agent_runs` 与 `conversation_states.focus`：
正文和反馈仍在消息表，执行仍在 agent_runs，版本树在 focus 保留键。
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.conversation import branch_store
from app.conversation.branching import (
    BranchGroup,
    BranchLayout,
    BranchVersion,
    find_active_turn,
    find_version_by_user_message,
    iter_active_turns,
    load_branch_layout,
)
from app.conversation.dto import (
    MessageRecord,
    RunRecord,
    message_record,
    run_record,
)
from app.conversation.errors import (
    BranchConflict,
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
    MessageNotFound,
    MessageSubmissionStateError,
)
from app.conversation.models import AgentRun, Conversation, Message
from app.conversation.service import (
    ALLOWED_MESSAGE_SOURCES,
    SessionProvider,
    create_user_message_and_run,
    validate_canvas,
    validate_client_message_id,
    validate_message_content,
)

VersionAction = Literal["EDIT", "REGENERATE", "RETRY"]
_ACTION_ORIGIN = {
    "EDIT": "edit",
    "REGENERATE": "regenerate",
    "RETRY": "retry",
}


@dataclass(frozen=True)
class BranchTurnView:
    turn_id: uuid.UUID
    version_id: uuid.UUID
    version_position: int
    version_count: int
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID | None
    run_id: uuid.UUID | None
    question: str
    answer: str
    assistant_status: str | None
    run_status: str | None
    error_code: str | None
    citations: list[object]
    feedback: str | None
    canvas: dict[str, Any] | None


@dataclass(frozen=True)
class BranchVersionSubmission:
    message: MessageRecord
    run: RunRecord
    turn_id: uuid.UUID
    version_position: int
    version_count: int


@dataclass(frozen=True)
class _ConversationData:
    messages: list[Message]
    messages_by_id: dict[uuid.UUID, Message]
    messages_by_client_id: dict[str, Message]
    runs_by_id: dict[uuid.UUID, AgentRun]
    runs_by_user_message: dict[uuid.UUID, AgentRun]
    runs_by_client_id: dict[str, AgentRun]

    def linear_pairs(self) -> list[tuple[Message, Message | None]]:
        pairs: list[list[Any]] = []
        for message in self.messages:
            if message.role == "user":
                pairs.append([message, None])
            elif message.role == "assistant" and pairs:
                pairs[-1][1] = message
        return [(item[0], item[1]) for item in pairs]


def _conversation_row(session: Session, conversation_id: uuid.UUID) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise ConversationNotFound("会话不存在或已被删除")
    return conversation


def _load_data(session: Session, conversation_id: uuid.UUID) -> _ConversationData:
    messages = list(
        session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(
                Message.created_at.asc(), literal_column("messages.rowid").asc()
            )
        )
    )
    runs = list(
        session.scalars(
            select(AgentRun)
            .where(AgentRun.conversation_id == conversation_id)
            .order_by(
                AgentRun.started_at.asc(), literal_column("agent_runs.rowid").asc()
            )
        )
    )
    messages_by_id = {row.id: row for row in messages}
    messages_by_client_id = {row.client_message_id: row for row in messages}
    runs_by_id = {row.id: row for row in runs}
    runs_by_user_message = {row.message_id: row for row in runs}
    runs_by_client_id = {f"assistant:{row.id}": row for row in runs}
    return _ConversationData(
        messages=messages,
        messages_by_id=messages_by_id,
        messages_by_client_id=messages_by_client_id,
        runs_by_id=runs_by_id,
        runs_by_user_message=runs_by_user_message,
        runs_by_client_id=runs_by_client_id,
    )


def _assistant_for_version(
    data: _ConversationData, version: BranchVersion
) -> Message | None:
    if version.run_id is not None:
        assistant = data.messages_by_client_id.get(f"assistant:{version.run_id}")
        if assistant is not None:
            return assistant
    if version.assistant_message_id is not None:
        return data.messages_by_id.get(version.assistant_message_id)
    return None


def _view_item(
    data: _ConversationData,
    *,
    group: BranchGroup,
    version: BranchVersion,
    position: int,
) -> BranchTurnView | None:
    user = data.messages_by_id.get(version.user_message_id)
    if user is None:
        return None
    assistant = _assistant_for_version(data, version)
    run = data.runs_by_id.get(version.run_id) if version.run_id is not None else None
    return BranchTurnView(
        turn_id=group.id,
        version_id=version.id,
        version_position=position,
        version_count=len(group.versions),
        user_message_id=version.user_message_id,
        assistant_message_id=assistant.id if assistant is not None else None,
        run_id=version.run_id if version.run_id is not None else (
            run.id if run is not None else None
        ),
        question=user.content,
        answer=assistant.content if assistant is not None else "",
        assistant_status=assistant.status if assistant is not None else None,
        run_status=run.status if run is not None else None,
        error_code=run.error_code if run is not None else None,
        citations=list(assistant.citations or []) if assistant is not None else [],
        feedback=assistant.feedback if assistant is not None else None,
        canvas=copy.deepcopy(version.canvas),
    )


def _view_for_layout(layout: BranchLayout, data: _ConversationData) -> list[BranchTurnView]:
    items: list[BranchTurnView] = []
    for group, version in iter_active_turns(layout):
        item = _view_item(data, group=group, version=version, position=group.active)
        if item is not None:
            items.append(item)
    return items


def _linear_view(data: _ConversationData) -> list[BranchTurnView]:
    items: list[BranchTurnView] = []
    for user, assistant in data.linear_pairs():
        run = data.runs_by_user_message.get(user.id)
        if run is None and assistant is not None:
            run = data.runs_by_client_id.get(assistant.client_message_id)
        if assistant is None and run is not None:
            assistant = data.messages_by_client_id.get(f"assistant:{run.id}")
        items.append(
            BranchTurnView(
                turn_id=user.id,
                version_id=user.id,
                version_position=0,
                version_count=1,
                user_message_id=user.id,
                assistant_message_id=assistant.id if assistant is not None else None,
                run_id=run.id if run is not None else None,
                question=user.content,
                answer=assistant.content if assistant is not None else "",
                assistant_status=assistant.status if assistant is not None else None,
                run_status=run.status if run is not None else None,
                error_code=run.error_code if run is not None else None,
                citations=list(assistant.citations or []) if assistant is not None else [],
                feedback=assistant.feedback if assistant is not None else None,
                canvas=None,
            )
        )
    return items


def _materialize_layout(data: _ConversationData) -> BranchLayout:
    groups: list[BranchGroup] = []
    for user, assistant in data.linear_pairs():
        run = data.runs_by_user_message.get(user.id)
        if run is None and assistant is not None:
            run = data.runs_by_client_id.get(assistant.client_message_id)
        groups.append(
            BranchGroup(
                id=user.id,
                active=0,
                versions=[
                    BranchVersion(
                        id=user.id,
                        user_message_id=user.id,
                        run_id=run.id if run is not None else None,
                        assistant_message_id=assistant.id if assistant is not None else None,
                        origin="message",
                        canvas=None,
                    )
                ],
            )
        )
    for index in range(len(groups) - 2, -1, -1):
        groups[index].versions[0].followups = [groups[index + 1]]
    return BranchLayout(roots=[groups[0]] if groups else [])


def get_branch_view(
    session: Session, conversation_id: uuid.UUID
) -> list[BranchTurnView]:
    _conversation_row(session, conversation_id)
    data = _load_data(session, conversation_id)
    layout = branch_store.read_layout(session, conversation_id)
    if layout is not None and layout.roots:
        return _view_for_layout(layout, data)
    return _linear_view(data)


def select_branch_version(
    session: Session,
    conversation_id: uuid.UUID,
    *,
    turn_id: uuid.UUID,
    version_position: int,
    canvas: dict[str, object] | None,
) -> list[BranchTurnView]:
    validated_canvas = validate_canvas(canvas)
    _conversation_row(session, conversation_id)
    if isinstance(version_position, bool) or not isinstance(version_position, int):
        raise ConversationValidationError("版本位置必须是非负整数")
    data = _load_data(session, conversation_id)
    layout = branch_store.read_layout(session, conversation_id)
    if layout is None or not layout.roots:
        linear = _linear_view(data)
        matched_linear = next(
            (item for item in linear if item.turn_id == turn_id), None
        )
        if matched_linear is None:
            raise BranchConflict("目标版本在当前对话分支中不存在")
        if version_position != 0 or len(linear) != 1:
            raise ConversationValidationError("版本位置不合法")
        return linear
    matched = next(
        (group for group, _version in iter_active_turns(layout) if group.id == turn_id),
        None,
    )
    if matched is None:
        raise BranchConflict("目标版本在当前对话分支中不存在")
    if version_position < 0 or version_position >= len(matched.versions):
        raise ConversationValidationError("版本位置不合法")
    if validated_canvas is not None:
        matched.versions[matched.active].canvas = copy.deepcopy(validated_canvas)
    matched.active = version_position
    branch_store.write_layout(session, conversation_id, layout)
    return _view_for_layout(layout, data)


def _version_metadata(
    layout: BranchLayout | None, user_message_id: uuid.UUID
) -> tuple[uuid.UUID, int, int]:
    if layout is not None:
        found = find_version_by_user_message(layout, user_message_id)
        if found is not None:
            group, index, _version = found
            return group.id, index, len(group.versions)
    return user_message_id, 0, 1


def _existing_version_submission(
    session: Session,
    conversation_id: uuid.UUID,
    existing: Message,
    *,
    target_message_id: uuid.UUID,
    action: VersionAction,
    content: str | None,
) -> BranchVersionSubmission:
    if existing.role != "user":
        raise ClientMessageConflict("同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试")
    if action == "EDIT":
        if content is None or existing.content != content:
            raise ClientMessageConflict("同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试")
    else:
        target = session.get(Message, target_message_id)
        if (
            target is None
            or target.conversation_id != conversation_id
            or target.role != "user"
            or existing.content != target.content
        ):
            raise ClientMessageConflict("同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试")
    run = session.scalar(
        select(AgentRun)
        .where(
            AgentRun.conversation_id == conversation_id,
            AgentRun.message_id == existing.id,
        )
        .order_by(AgentRun.started_at.asc(), literal_column("agent_runs.rowid").asc())
    )
    if run is None:
        raise MessageSubmissionStateError("消息缺少执行记录，无法幂等重放")
    layout = branch_store.read_layout(session, conversation_id)
    turn_id, position, count = _version_metadata(layout, existing.id)
    return BranchVersionSubmission(
        message=message_record(existing),
        run=run_record(run),
        turn_id=turn_id,
        version_position=position,
        version_count=count,
    )


def _submit_version_once(
    session: Session,
    conversation_id: uuid.UUID,
    target_message_id: uuid.UUID,
    *,
    client_message_id: str,
    action: VersionAction,
    content: str | None,
    source: str,
    canvas: dict[str, object] | None,
) -> BranchVersionSubmission:
    conversation = _conversation_row(session, conversation_id)
    existing = session.scalar(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_message_id == client_message_id,
        )
    )
    if existing is not None:
        return _existing_version_submission(
            session,
            conversation_id,
            existing,
            target_message_id=target_message_id,
            action=action,
            content=content,
        )
    data = _load_data(session, conversation_id)
    target = data.messages_by_id.get(target_message_id)
    if (
        target is None
        or target.conversation_id != conversation_id
        or target.role != "user"
    ):
        raise MessageNotFound("消息不存在或不属于当前会话")
    layout = load_branch_layout(branch_store.read_focus(session, conversation_id))
    if layout is None:
        layout = _materialize_layout(data)
    active = find_active_turn(layout, target.id)
    if active is None:
        raise BranchConflict("目标消息不在当前对话分支中，请先切换到对应版本")
    group, active_version = active
    base_user = data.messages_by_id.get(active_version.user_message_id)
    base_content = base_user.content if base_user is not None else target.content
    new_content = (
        validate_message_content(content if content is not None else "")
        if action == "EDIT"
        else validate_message_content(base_content)
    )
    message, run = create_user_message_and_run(
        session,
        conversation,
        client_message_id=client_message_id,
        content=new_content,
        source=source,
    )
    if canvas is not None:
        active_version.canvas = copy.deepcopy(canvas)
    new_version = BranchVersion(
        id=uuid.uuid4(),
        user_message_id=message.id,
        run_id=run.id,
        origin=_ACTION_ORIGIN[action],
        canvas=copy.deepcopy(canvas),
    )
    group.versions.append(new_version)
    group.active = len(group.versions) - 1
    branch_store.write_layout(session, conversation_id, layout)
    return BranchVersionSubmission(
        message=message_record(message),
        run=run_record(run),
        turn_id=group.id,
        version_position=group.active,
        version_count=len(group.versions),
    )


def submit_version_with_retry(
    database: SessionProvider,
    conversation_id: uuid.UUID,
    target_message_id: uuid.UUID,
    *,
    client_message_id: str,
    action: VersionAction,
    content: str | None,
    source: str,
    canvas: dict[str, object] | None,
) -> BranchVersionSubmission:
    validate_client_message_id(client_message_id)
    if source not in ALLOWED_MESSAGE_SOURCES:
        raise ConversationValidationError("消息来源仅支持 text 或 voice")
    if action not in _ACTION_ORIGIN:
        raise ConversationValidationError("版本动作仅支持 EDIT、REGENERATE 或 RETRY")
    if action == "EDIT":
        if content is None:
            raise ConversationValidationError("编辑消息必须提供新内容")
        validate_message_content(content)
    elif content is not None:
        raise ConversationValidationError("仅编辑动作可以提供新内容")
    validated_canvas = validate_canvas(canvas)
    last_error: IntegrityError | None = None
    for _attempt in range(2):
        try:
            with database.session() as session:
                return _submit_version_once(
                    session,
                    conversation_id,
                    target_message_id,
                    client_message_id=client_message_id,
                    action=action,
                    content=content,
                    source=source,
                    canvas=validated_canvas,
                )
        except IntegrityError as error:
            last_error = error
    assert last_error is not None
    raise last_error


__all__ = [
    "BranchTurnView",
    "BranchVersionSubmission",
    "VersionAction",
    "get_branch_view",
    "select_branch_version",
    "submit_version_with_retry",
]
