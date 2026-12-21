from __future__ import annotations

import re
import uuid
from contextlib import AbstractContextManager
from typing import Protocol

from sqlalchemy import delete, literal_column, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.conversation.branch_store import (
    add_write_guarded_run,
    append_followup_if_branched,
)
from app.conversation.branching import validate_canvas_snapshot
from app.conversation.dto import (
    ConversationDetail,
    ConversationRecord,
    MessageRecord,
    MessageSubmission,
    conversation_record,
    message_record,
    run_record,
)
from app.conversation.errors import (
    ClientMessageConflict,
    ConversationNotFound,
    ConversationValidationError,
    MessageNotFound,
    MessageSubmissionStateError,
    StateValidationError,
)
from app.conversation.models import AgentRun, Conversation, ConversationState, Message
from app.conversation.state import (
    ConversationStateData,
    initialize_conversation_state,
    read_conversation_state,
)
from app.core.time import utc_now
from app.ticketing.models import PendingOperationRecord

MAX_TITLE_LENGTH = 200
AUTO_TITLE_LENGTH = 24
MAX_CLIENT_MESSAGE_ID_LENGTH = 128
ALLOWED_MESSAGE_SOURCES = frozenset({"text", "voice"})
USER_MESSAGE_ROLE = "user"
USER_MESSAGE_STATUS = "COMPLETED"
INITIAL_RUN_STATUS = "PENDING"
_WHITESPACE = re.compile(r"\s+")


class SessionProvider(Protocol):
    def session(self) -> AbstractContextManager[Session]: ...


def validate_create_title(title: str | None) -> str | None:
    if title is None:
        return None
    if not isinstance(title, str):
        raise ConversationValidationError("会话标题必须是文本")
    stripped = title.strip()
    if not stripped:
        return None
    if len(stripped) > MAX_TITLE_LENGTH:
        raise ConversationValidationError(f"会话标题不能超过 {MAX_TITLE_LENGTH} 个字符")
    return stripped


def validate_rename_title(title: str) -> str:
    if not isinstance(title, str):
        raise ConversationValidationError("会话标题必须是文本")
    stripped = title.strip()
    if not stripped:
        raise ConversationValidationError("会话标题不能为空")
    if len(stripped) > MAX_TITLE_LENGTH:
        raise ConversationValidationError(f"会话标题不能超过 {MAX_TITLE_LENGTH} 个字符")
    return stripped


def validate_client_message_id(client_message_id: str) -> str:
    if not isinstance(client_message_id, str) or not client_message_id.strip():
        raise ConversationValidationError("client_message_id 不能为空")
    if len(client_message_id) > MAX_CLIENT_MESSAGE_ID_LENGTH:
        raise ConversationValidationError(
            f"client_message_id 不能超过 {MAX_CLIENT_MESSAGE_ID_LENGTH} 个字符"
        )
    return client_message_id


def validate_message_content(content: str) -> str:
    if not isinstance(content, str) or not content.strip():
        raise ConversationValidationError("消息内容不能为空")
    return content


def auto_title(content: str) -> str:
    normalized = _WHITESPACE.sub(" ", content).strip()
    if not normalized:
        return "新对话"
    if len(normalized) <= AUTO_TITLE_LENGTH:
        return normalized
    return normalized[: AUTO_TITLE_LENGTH - 1] + "…"


def _conversation_row(session: Session, conversation_id: uuid.UUID) -> Conversation:
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        raise ConversationNotFound("会话不存在或已被删除")
    return conversation


def list_conversations(session: Session, q: str | None = None) -> list[ConversationRecord]:
    statement = select(Conversation)
    if q is not None and q.strip():
        statement = statement.where(
            Conversation.title.is_not(None),
            Conversation.title.contains(q.strip(), autoescape=True),
        )
    statement = statement.order_by(Conversation.updated_at.desc(), Conversation.id.desc())
    return [conversation_record(row) for row in session.scalars(statement)]


def get_conversation(session: Session, conversation_id: uuid.UUID) -> ConversationRecord:
    return conversation_record(_conversation_row(session, conversation_id))


def get_conversation_detail(
    session: Session, conversation_id: uuid.UUID
) -> ConversationDetail:
    row = _conversation_row(session, conversation_id)
    state = read_conversation_state(session, conversation_id) or ConversationStateData()
    return ConversationDetail(conversation=conversation_record(row), state=state)


def create_conversation(session: Session, title: str | None = None) -> ConversationRecord:
    now = utc_now()
    conversation = Conversation(
        id=uuid.uuid4(),
        title=validate_create_title(title),
        created_at=now,
        updated_at=now,
    )
    session.add(conversation)
    session.flush()
    initialize_conversation_state(session, conversation.id)
    session.flush()
    return conversation_record(conversation)


def rename_conversation(
    session: Session, conversation_id: uuid.UUID, title: str
) -> ConversationRecord:
    conversation = _conversation_row(session, conversation_id)
    conversation.title = validate_rename_title(title)
    conversation.updated_at = utc_now()
    session.flush()
    return conversation_record(conversation)


def delete_conversation(session: Session, conversation_id: uuid.UUID) -> None:
    conversation = _conversation_row(session, conversation_id)
    # 只清理会话私有数据，显式按 conversation_id 限定；独立保存的计划、乘车人、
    # 订单与票据等业务记录不属于本清理范围，后续域表也不得在此级联删除。
    session.execute(delete(AgentRun).where(AgentRun.conversation_id == conversation_id))
    session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    session.execute(
        delete(ConversationState).where(ConversationState.conversation_id == conversation_id)
    )
    # 只清理未提交待办；已成功操作记录由外键解除会话关联并保留，订单/票/事件独立保留。
    session.execute(
        delete(PendingOperationRecord).where(
            PendingOperationRecord.conversation_id == conversation_id,
            PendingOperationRecord.status != "SUCCEEDED",
        )
    )
    session.delete(conversation)
    session.flush()


def list_messages(session: Session, conversation_id: uuid.UUID) -> list[MessageRecord]:
    _conversation_row(session, conversation_id)
    statement = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc(), literal_column("messages.rowid").asc())
    )
    return [message_record(row) for row in session.scalars(statement)]


def _validate_message_input(client_message_id: str, content: str, source: str) -> None:
    validate_client_message_id(client_message_id)
    validate_message_content(content)
    if source not in ALLOWED_MESSAGE_SOURCES:
        raise ConversationValidationError("消息来源仅支持 text 或 voice")


def _existing_submission(
    session: Session, conversation_id: uuid.UUID, existing: Message, content: str
) -> MessageSubmission:
    if existing.content != content:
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
    return MessageSubmission(message=message_record(existing), run=run_record(run))


def validate_canvas(canvas: object) -> dict[str, object] | None:
    try:
        return validate_canvas_snapshot(canvas)
    except ValueError as error:
        raise ConversationValidationError(str(error)) from error


def create_user_message_and_run(
    session: Session,
    conversation: Conversation,
    *,
    client_message_id: str,
    content: str,
    source: str,
) -> tuple[Message, AgentRun]:
    """在调用方事务内创建用户消息与待执行记录，供普通消息与分支版本共用。"""
    _validate_message_input(client_message_id, content, source)
    now = utc_now()
    message = Message(
        id=uuid.uuid4(),
        conversation_id=conversation.id,
        client_message_id=client_message_id,
        role=USER_MESSAGE_ROLE,
        content=content,
        citations=[],
        status=USER_MESSAGE_STATUS,
        feedback=None,
        created_at=now,
    )
    session.add(message)
    session.flush()
    run = AgentRun(
        id=uuid.uuid4(),
        conversation_id=conversation.id,
        message_id=message.id,
        status=INITIAL_RUN_STATUS,
        started_at=now,
        finished_at=None,
        last_sequence=0,
        token_usage=None,
        error_code=None,
    )
    session.add(run)
    if conversation.title is None or not conversation.title.strip():
        conversation.title = auto_title(content)
    conversation.updated_at = now
    session.flush()
    return message, run


def submit_message(
    session: Session,
    conversation_id: uuid.UUID,
    *,
    client_message_id: str,
    content: str,
    source: str,
    canvas: dict[str, object] | None = None,
    write_guard: bool = False,
) -> MessageSubmission:
    _validate_message_input(client_message_id, content, source)
    validated_canvas = validate_canvas(canvas)
    conversation = _conversation_row(session, conversation_id)
    existing = session.scalar(
        select(Message).where(
            Message.conversation_id == conversation_id,
            Message.client_message_id == client_message_id,
        )
    )
    if existing is not None:
        # 幂等重放不新增消息或执行，也不更新时间或标题。
        return _existing_submission(session, conversation_id, existing, content)

    message, run = create_user_message_and_run(
        session,
        conversation,
        client_message_id=client_message_id,
        content=content,
        source=source,
    )
    append_followup_if_branched(
        session,
        conversation_id,
        user_message_id=message.id,
        run_id=run.id,
        canvas=validated_canvas,
    )
    if write_guard:
        add_write_guarded_run(session, conversation_id, run.id)
    return MessageSubmission(message=message_record(message), run=run_record(run))


def submit_message_with_retry(
    database: SessionProvider,
    conversation_id: uuid.UUID,
    *,
    client_message_id: str,
    content: str,
    source: str,
    canvas: dict[str, object] | None = None,
    write_guard: bool = False,
) -> MessageSubmission:
    """并发重复提交时唯一约束可能先于第二次查询拦截；回滚后按幂等语义重读。"""
    last_error: IntegrityError | None = None
    for _attempt in range(2):
        try:
            with database.session() as session:
                return submit_message(
                    session,
                    conversation_id,
                    client_message_id=client_message_id,
                    content=content,
                    source=source,
                    canvas=canvas,
                    write_guard=write_guard,
                )
        except IntegrityError as error:
            last_error = error
    assert last_error is not None
    raise last_error


def update_message_feedback(
    session: Session,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    value: str | None,
) -> MessageRecord:
    _conversation_row(session, conversation_id)
    message = session.get(Message, message_id)
    if message is None or message.conversation_id != conversation_id:
        raise MessageNotFound("消息不存在或不属于当前会话")
    if message.role != "assistant":
        raise ConversationValidationError("仅助手回复可以保存反馈")
    if value not in {None, "UP", "DOWN"}:
        raise ConversationValidationError("反馈值仅支持 UP、DOWN 或 null")
    message.feedback = value
    session.flush()
    return message_record(message)


__all__ = [
    "ConversationNotFound",
    "ConversationValidationError",
    "ClientMessageConflict",
    "StateValidationError",
    "MessageNotFound",
    "MessageSubmission",
    "auto_title",
    "create_conversation",
    "create_user_message_and_run",
    "delete_conversation",
    "get_conversation",
    "get_conversation_detail",
    "list_conversations",
    "list_messages",
    "rename_conversation",
    "submit_message",
    "submit_message_with_retry",
    "update_message_feedback",
    "utc_now",
    "validate_canvas",
    "validate_client_message_id",
    "validate_create_title",
    "validate_message_content",
    "validate_rename_title",
]
