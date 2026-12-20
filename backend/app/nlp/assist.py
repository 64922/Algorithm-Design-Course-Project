"""DeepSeek 结构化辅助解析协议、真实客户端与后端严格校验。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from app.core.config import Settings
from app.nlp.labels import ASSIST_ALLOWED_FIELDS, BusinessIntent
from app.nlp.normalizers import (
    extract_dates,
    extract_passenger_counts,
    extract_times,
    find_seat_types,
    find_train_number,
    find_train_types,
    resolve_location_name,
)
from app.nlp.rules import find_policy_topic
from app.nlp.schemas import AssistProposal, CanonicalValue, StateUpdate


@dataclass(frozen=True)
class AssistRequest:
    text: str
    session_time: str
    business_intents: list[str]
    supervisor_labels: list[str]
    fields: list[dict[str, Any]]
    missing_fields: list[str]
    clarification_fields: list[str]
    conflicts: list[str]
    allowed_intents: list[str] = field(
        default_factory=lambda: [item.value for item in BusinessIntent]
    )
    allowed_fields: list[str] = field(default_factory=lambda: list(ASSIST_ALLOWED_FIELDS))

    def payload(self) -> dict[str, Any]:
        return {
            "raw_text": self.text,
            "session_time": self.session_time,
            "timezone": "Asia/Shanghai",
            "rule_intents": self.business_intents,
            "supervisor_labels": self.supervisor_labels,
            "known_fields": self.fields,
            "missing_fields": self.missing_fields,
            "clarification_fields": self.clarification_fields,
            "conflicts": self.conflicts,
            "allowed_intents": self.allowed_intents,
            "allowed_fields": self.allowed_fields,
        }


class SemanticAssist(Protocol):
    async def propose(self, request: AssistRequest) -> str: ...


class AssistNotConfigured(RuntimeError):
    def __init__(self, reason: str = "ASSIST_NOT_CONFIGURED") -> None:
        super().__init__(reason)
        self.reason = reason


class AssistTimeout(RuntimeError):
    def __init__(self, reason: str = "ASSIST_TIMEOUT") -> None:
        super().__init__(reason)
        self.reason = reason


class AssistUnavailable(RuntimeError):
    def __init__(self, reason: str = "ASSIST_UNAVAILABLE") -> None:
        super().__init__(reason)
        self.reason = reason


class AssistRejected(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ValidatedField:
    field: str
    raw_text: str
    start: int
    end: int
    value: CanonicalValue


@dataclass(frozen=True)
class ValidatedAssist:
    intents: list[BusinessIntent]
    fields: list[ValidatedField]


ASSIST_SYSTEM_INSTRUCTION = (
    "你是 RailMind 的结构化语义辅助解析器。只输出一个 JSON 对象，不要输出 Markdown 或解释。"
    "JSON 字段仅限 intents、fields、explanation。intents 只能使用 allowed_intents 中的值；"
    "fields 每项仅含 field、raw_text、start、end、value，field 只能使用 allowed_fields 中的值；"
    "raw_text 必须是原话的子串，start/end 为原话半开字符区间，value 为规范值。"
    "不得编造原文依据，不得输出交易授权或确认，不得改变原文没有的条件。"
)


class DeepSeekSemanticAssist:
    """通过 OpenAI 兼容 SDK 调用 DeepSeek 非流式结构化辅助；密钥不进入日志。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def propose(self, request: AssistRequest) -> str:
        key = self._settings.deepseek_api_key
        secret = key.get_secret_value().strip() if key is not None else ""
        if not secret:
            raise AssistNotConfigured("DEEPSEEK_NOT_CONFIGURED")
        try:
            from openai import (
                APIConnectionError,
                APIStatusError,
                APITimeoutError,
                AsyncOpenAI,
                AuthenticationError,
                PermissionDeniedError,
                RateLimitError,
            )
        except Exception as error:
            raise AssistUnavailable("ASSIST_RUNTIME_UNAVAILABLE") from error
        client = AsyncOpenAI(
            api_key=secret,
            base_url=self._settings.deepseek_base_url,
            timeout=self._settings.deepseek_timeout_seconds,
            max_retries=0,
        )
        try:
            messages: Any = [
                {"role": "system", "content": ASSIST_SYSTEM_INSTRUCTION},
                {
                    "role": "user",
                    "content": json.dumps(request.payload(), ensure_ascii=False),
                },
            ]
            try:
                response = await client.chat.completions.create(
                    model=self._settings.deepseek_model,
                    messages=messages,
                    stream=False,
                    response_format={"type": "json_object"},
                )
            except (APITimeoutError, TimeoutError) as error:
                raise AssistTimeout("ASSIST_TIMEOUT") from error
            except (AuthenticationError, PermissionDeniedError) as error:
                raise AssistUnavailable("ASSIST_AUTH_ERROR") from error
            except (RateLimitError, APIStatusError, APIConnectionError) as error:
                raise AssistUnavailable("ASSIST_UNAVAILABLE") from error
            except Exception as error:
                raise AssistUnavailable("ASSIST_UNAVAILABLE") from error
            choices = response.choices
            if not choices:
                raise AssistUnavailable("ASSIST_EMPTY_RESPONSE")
            content = getattr(choices[0].message, "content", None)
            if not isinstance(content, str) or not content.strip():
                raise AssistUnavailable("ASSIST_EMPTY_RESPONSE")
            return content
        finally:
            await client.close()


def _normalized(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def _parse_proposal(raw_output: str) -> AssistProposal:
    if not isinstance(raw_output, str):
        raise AssistRejected("INVALID_JSON")
    stripped = raw_output.strip()
    try:
        payload = json.loads(stripped)
    except (json.JSONDecodeError, ValueError) as error:
        raise AssistRejected("INVALID_JSON") from error
    if not isinstance(payload, dict):
        raise AssistRejected("SCHEMA_INVALID")
    try:
        return AssistProposal.model_validate(payload)
    except ValidationError as error:
        errors = error.errors()
        for detail in errors:
            loc = tuple(str(part) for part in detail.get("loc", ()))
            kind = str(detail.get("type", ""))
            if kind == "extra_forbidden":
                raise AssistRejected("UNKNOWN_FIELD") from error
            if "field" in loc and kind in {"literal_error", "enum"}:
                raise AssistRejected("UNKNOWN_FIELD") from error
            if loc and loc[0] == "intents" and kind in {"enum", "literal_error"}:
                raise AssistRejected("UNKNOWN_INTENT") from error
        raise AssistRejected("SCHEMA_INVALID") from error


def _canonical_field_value(
    field_name: str,
    raw_text: str,
    value: str | int,
    *,
    session_time: datetime,
) -> Any:
    if field_name in {"origin", "destination"}:
        raw_location = resolve_location_name(raw_text)
        if raw_location is None:
            raise AssistRejected("UNGROUNDED_VALUE")
        proposed = resolve_location_name(str(value))
        if proposed is None or _normalized(proposed) != _normalized(raw_location):
            raise AssistRejected("UNGROUNDED_VALUE")
        return raw_location
    if field_name in {"departure_date", "return_date"}:
        dates, _issues = extract_dates(raw_text, session_time)
        if len(dates) != 1:
            raise AssistRejected("UNGROUNDED_VALUE")
        iso = dates[0].value.isoformat()
        if str(value) != iso:
            raise AssistRejected("UNGROUNDED_VALUE")
        return iso
    if field_name in {
        "departure_after", "departure_before", "arrival_after", "arrival_before"
    }:
        times = extract_times(raw_text)
        direction = "DEPARTURE" if field_name.startswith("departure") else "ARRIVAL"
        kind = "after" if field_name.endswith("after") else "before"
        candidates: list[str] = []
        for item in times:
            if item.direction != direction:
                continue
            bound = item.after if kind == "after" else item.before
            if bound is not None:
                candidates.append(bound)
        if str(value) not in candidates:
            raise AssistRejected("UNGROUNDED_VALUE")
        return str(value)
    if field_name == "seat_type":
        values = {item.value for item in find_seat_types(raw_text)}
        if str(value) not in values:
            raise AssistRejected("UNGROUNDED_VALUE")
        return str(value)
    if field_name == "train_type":
        values = {item.value for item in find_train_types(raw_text)}
        if str(value) not in values:
            raise AssistRejected("UNGROUNDED_VALUE")
        return str(value)
    if field_name == "passenger_count":
        counts = extract_passenger_counts(raw_text)
        distinct = {item.value for item in counts}
        if len(distinct) != 1:
            raise AssistRejected("UNGROUNDED_VALUE")
        count = next(iter(distinct))
        if count < 1 or count > 5:
            raise AssistRejected("INVALID_VALUE")
        if str(value) != str(count):
            raise AssistRejected("UNGROUNDED_VALUE")
        return count
    if field_name == "train_number":
        match = find_train_number(raw_text)
        if match is None or str(value).upper() != match.value:
            raise AssistRejected("UNGROUNDED_VALUE")
        return match.value
    if field_name == "policy_topic":
        topic = find_policy_topic(raw_text)
        if topic is None or str(value) != topic[0]:
            raise AssistRejected("UNGROUNDED_VALUE")
        return str(value)
    if field_name == "target_passenger":
        if raw_text not in {"小王", "小李", "小张", "小陈", "本人"} or str(value) != raw_text:
            raise AssistRejected("UNGROUNDED_VALUE")
        return str(value)
    if field_name == "target_segment":
        if "去程" in raw_text:
            canonical = "OUTBOUND"
        elif re.search(r"返程|回程", raw_text):
            canonical = "RETURN"
        else:
            raise AssistRejected("UNGROUNDED_VALUE")
        if str(value) != canonical:
            raise AssistRejected("UNGROUNDED_VALUE")
        return canonical
    if field_name == "fee_action":
        if re.search(r"改签|改", raw_text):
            canonical = "CHANGE"
        elif re.search(r"退票|退款|退", raw_text):
            canonical = "REFUND"
        else:
            raise AssistRejected("UNGROUNDED_VALUE")
        if str(value) != canonical:
            raise AssistRejected("UNGROUNDED_VALUE")
        return canonical
    raise AssistRejected("UNKNOWN_FIELD")


def validate_proposal(
    raw_output: str,
    *,
    text: str,
    session_time: datetime,
    existing_updates: list[StateUpdate],
) -> ValidatedAssist:
    proposal = _parse_proposal(raw_output)
    existing: dict[str, Any] = {}
    for update in existing_updates:
        existing[update.field] = _normalized(update.value)
    validated_fields: list[ValidatedField] = []
    for item in proposal.fields:
        if item.start < 0 or item.end > len(text) or item.start >= item.end:
            raise AssistRejected("SPAN_MISMATCH")
        if text[item.start:item.end] != item.raw_text:
            raise AssistRejected("SPAN_MISMATCH")
        canonical = _canonical_field_value(
            item.field, item.raw_text, item.value, session_time=session_time
        )
        normalized = _normalized(canonical)
        if item.field in existing:
            if existing[item.field] == normalized:
                continue
            raise AssistRejected("CONFLICTING_VALUE")
        existing[item.field] = normalized
        validated_fields.append(ValidatedField(
            field=item.field,
            raw_text=item.raw_text,
            start=item.start,
            end=item.end,
            value=canonical,
        ))
    return ValidatedAssist(intents=list(proposal.intents), fields=validated_fields)


__all__ = [
    "ASSIST_SYSTEM_INSTRUCTION",
    "AssistNotConfigured",
    "AssistRejected",
    "AssistRequest",
    "AssistTimeout",
    "AssistUnavailable",
    "DeepSeekSemanticAssist",
    "SemanticAssist",
    "ValidatedAssist",
    "ValidatedField",
    "validate_proposal",
]
