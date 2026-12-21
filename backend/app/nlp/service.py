"""业务语义解析服务：本地 E1 + 规则 + 受控 DeepSeek 辅助与后端校验。"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.config import Settings
from app.nlp.assist import (
    AssistNotConfigured,
    AssistRejected,
    AssistRequest,
    AssistTimeout,
    AssistUnavailable,
    DeepSeekSemanticAssist,
    SemanticAssist,
    validate_proposal,
)
from app.nlp.assist_merge import merge_validated_assist
from app.nlp.intent_rules import apply_confirmation_rules, requires_user_confirmation
from app.nlp.labels import (
    FROZEN_SUPERVISOR_INTENT_LABELS,
    BusinessIntent,
    SupervisorEntityType,
    SupervisorIntentLabel,
)
from app.nlp.local_model import (
    E1LocalNluPredictor,
    LocalModelError,
    LocalModelInferenceError,
    LocalModelLoadError,
    LocalModelMissingError,
    LocalNluPredictor,
    LocalPrediction,
    OverlongUtteranceError,
)
from app.nlp.rules import RuleParse, parse_rules
from app.nlp.schemas import (
    AssistantInfo,
    Conflict,
    LocalModelInfo,
    ModelExecutionStatus,
    ParseResult,
    StateUpdate,
    SupervisorEntity,
    SupervisorPrediction,
)

logger = logging.getLogger("railmind")
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_COMPLEX_REFERENCE_RE = re.compile(
    r"它|它们|前者|后者|那套|这套|刚才那个|上面那个|之前的那个|那个方案|这个方案"
)
_ASSIST_MAX_PROBABILITY = 0.60


@dataclass(frozen=True)
class _LocalOutcome:
    supervisor: SupervisorPrediction
    local_model: LocalModelInfo
    degraded_reasons: tuple[str, ...]


class SemanticService:
    def __init__(
        self,
        *,
        local_predictor: LocalNluPredictor,
        assist_parser: SemanticAssist | None = None,
        max_concurrency: int = 2,
        assist_timeout_seconds: float | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("语义解析并发上限必须大于 0")
        self._local = local_predictor
        self._assist = assist_parser
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._assist_timeout_seconds = assist_timeout_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> SemanticService:
        return cls(
            local_predictor=E1LocalNluPredictor(settings.nlp_model_dir),
            assist_parser=DeepSeekSemanticAssist(settings),
            assist_timeout_seconds=settings.deepseek_timeout_seconds,
        )

    async def parse(
        self,
        text: str,
        *,
        session_time: datetime,
        revision: int = 1,
        allow_assist: bool = True,
    ) -> ParseResult:
        local_time = (
            session_time.replace(tzinfo=SHANGHAI_TZ)
            if session_time.tzinfo is None
            else session_time.astimezone(SHANGHAI_TZ)
        )
        async with self._semaphore:
            outcome, rules = await asyncio.to_thread(
                self._local_stage, text, local_time, revision
            )
        intents = list(rules.intents)
        updates = list(rules.updates)
        conflicts = list(rules.conflicts)
        missing = list(rules.missing_fields)
        clarification = list(rules.clarification_fields)
        degraded_reasons = list(outcome.degraded_reasons)
        assistant = AssistantInfo()

        if allow_assist and self._needs_assist(
            text, outcome.local_model, outcome.supervisor, rules
        ):
            assistant, intents, updates, conflicts, missing, clarification = (
                await self._apply_assist(
                    text=text,
                    local_time=local_time,
                    revision=revision,
                    rules=rules,
                    intents=intents,
                    updates=updates,
                    conflicts=conflicts,
                    missing=missing,
                    clarification=clarification,
                    outcome=outcome,
                    degraded_reasons=degraded_reasons,
                )
            )

        intents, confirmation_invalidated = apply_confirmation_rules(
            text, intents, fallback_invalidated=rules.confirmation_invalidated
        )
        applied = not conflicts
        if not applied:
            updates = []
            missing = []
            clarification = []
        next_question = [missing[0]] if missing else []
        normalized = list(updates)
        return ParseResult(
            raw_text=text,
            session_time=local_time.isoformat(),
            timezone="Asia/Shanghai",
            conversation_revision=revision,
            business_intents=intents,
            rule_confidence=rules.rule_confidence,
            requested_attributes=list(rules.requested_attributes),
            supervisor=outcome.supervisor,
            local_model=outcome.local_model,
            normalized_fields=normalized,
            state_updates=list(updates),
            missing_fields=missing,
            next_question_fields=next_question,
            clarification_fields=clarification,
            conflicts=conflicts,
            applied=applied,
            requires_backend_validation=True,
            authorized=False,
            requires_user_confirmation=requires_user_confirmation(intents),
            confirmation_invalidated=confirmation_invalidated,
            degraded=bool(degraded_reasons),
            degraded_reasons=list(dict.fromkeys(degraded_reasons)),
            assistant=assistant,
        )

    def _local_stage(
        self,
        text: str,
        local_time: datetime,
        revision: int,
    ) -> tuple[_LocalOutcome, RuleParse]:
        start = time.perf_counter()
        prediction: LocalPrediction | None = None
        reasons: list[str] = []
        status: ModelExecutionStatus = "OK"
        reason: str | None = None
        try:
            prediction = self._local.predict(text)
        except LocalModelMissingError as error:
            status, reason = "MISSING", error.reason
            reasons.append("LOCAL_MODEL_MISSING")
        except OverlongUtteranceError as error:
            status, reason = "OVERLONG", error.reason
            reasons.append("OVERLONG_UTTERANCE")
        except LocalModelLoadError as error:
            status, reason = "FAILED", error.reason
            reasons.append("LOCAL_MODEL_FAILED")
        except LocalModelInferenceError as error:
            status, reason = "FAILED", error.reason
            reasons.append("LOCAL_MODEL_FAILED")
        except LocalModelError as error:
            status, reason = "FAILED", error.reason
            reasons.append("LOCAL_MODEL_FAILED")
        except Exception as error:
            logger.warning("本地语义模型推理异常 error=%s", type(error).__name__)
            status, reason = "FAILED", "INFERENCE_ERROR"
            reasons.append("LOCAL_MODEL_FAILED")
        latency_ms = round((time.perf_counter() - start) * 1000.0, 3)
        supervisor = self._to_supervisor(prediction, len(text))
        local_info = LocalModelInfo(
            status=status,
            reason=reason,
            device=prediction.device if prediction is not None else None,
            latency_ms=latency_ms,
            artifact_version=prediction.artifact_version if prediction is not None else None,
        )
        try:
            rules = parse_rules(text, session_time=local_time, revision=revision)
        except Exception as error:
            logger.warning("业务语义规则解析异常 error=%s", type(error).__name__)
            rules = RuleParse(intents=[BusinessIntent.GENERAL_CHAT], rule_confidence="LOW")
            reasons.append("RULE_PARSE_FAILED")
        return _LocalOutcome(supervisor, local_info, tuple(reasons)), rules

    @staticmethod
    def _to_supervisor(
        prediction: LocalPrediction | None, text_length: int
    ) -> SupervisorPrediction:
        if prediction is None:
            return SupervisorPrediction()
        labels: list[SupervisorIntentLabel] = []
        for label in prediction.intent_labels:
            try:
                parsed = SupervisorIntentLabel(label)
            except ValueError:
                continue
            if parsed not in labels:
                labels.append(parsed)
        probabilities: dict[str, float] = {}
        for label in FROZEN_SUPERVISOR_INTENT_LABELS:
            raw = prediction.probabilities.get(label)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw):
                probabilities[label] = float(raw)
        thresholds: dict[str, float] = {}
        for label in FROZEN_SUPERVISOR_INTENT_LABELS:
            raw = prediction.thresholds.get(label)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(raw):
                thresholds[label] = float(raw)
        entities: list[SupervisorEntity] = []
        for entity in prediction.entities:
            try:
                entity_type = SupervisorEntityType(entity.type)
            except ValueError:
                continue
            if not (0 <= entity.start < entity.end <= text_length):
                continue
            entities.append(SupervisorEntity(
                type=entity_type,
                start=entity.start,
                end=entity.end,
                text=entity.text,
            ))
        return SupervisorPrediction(
            labels=labels,
            probabilities=probabilities,
            thresholds=thresholds,
            entities=entities,
            input_token_count=prediction.input_token_count,
        )

    @staticmethod
    def _needs_assist(
        text: str,
        local_model: LocalModelInfo,
        supervisor: SupervisorPrediction,
        rules: RuleParse,
    ) -> bool:
        if local_model.status == "OVERLONG":
            return True
        if _COMPLEX_REFERENCE_RE.search(text):
            return True
        if rules.conflicts:
            return True
        if local_model.status in {"MISSING", "FAILED"}:
            if BusinessIntent.OUT_OF_SCOPE in rules.intents:
                return True
            return rules.rule_confidence == "LOW" and bool(
                rules.updates or rules.requested_attributes or rules.clarification_fields
            )
        if local_model.status != "OK":
            return False
        if rules.rule_confidence == "LOW":
            return True
        if not supervisor.labels:
            return True
        if supervisor.probabilities:
            max_probability = max(supervisor.probabilities.values())
            if max_probability < _ASSIST_MAX_PROBABILITY:
                return True
        return False

    async def _apply_assist(
        self,
        *,
        text: str,
        local_time: datetime,
        revision: int,
        rules: RuleParse,
        intents: list[BusinessIntent],
        updates: list[StateUpdate],
        conflicts: list[Conflict],
        missing: list[str],
        clarification: list[str],
        outcome: _LocalOutcome,
        degraded_reasons: list[str],
    ) -> tuple[
        AssistantInfo,
        list[BusinessIntent],
        list[StateUpdate],
        list[Conflict],
        list[str],
        list[str],
    ]:
        if self._assist is None:
            degraded_reasons.append("ASSIST_NOT_CONFIGURED")
            return (
                AssistantInfo(status="NOT_CONFIGURED", reason="ASSIST_NOT_CONFIGURED"),
                intents, updates, conflicts, missing, clarification,
            )
        request = AssistRequest(
            text=text,
            session_time=local_time.isoformat(),
            business_intents=[item.value for item in intents],
            supervisor_labels=[item.value for item in outcome.supervisor.labels],
            fields=[
                {
                    "field": update.field,
                    "value": (
                        update.value.model_dump(mode="json")
                        if hasattr(update.value, "model_dump")
                        else update.value
                    ),
                    "raw_text": update.raw_text,
                    "start": update.start,
                    "end": update.end,
                }
                for update in updates
            ],
            missing_fields=missing,
            clarification_fields=clarification,
            conflicts=[conflict.code for conflict in conflicts],
        )
        try:
            if self._assist_timeout_seconds is not None:
                raw_output = await asyncio.wait_for(
                    self._assist.propose(request),
                    timeout=self._assist_timeout_seconds,
                )
            else:
                raw_output = await self._assist.propose(request)
            validated = validate_proposal(
                raw_output,
                text=text,
                session_time=local_time,
                existing_updates=updates,
            )
        except AssistNotConfigured as error:
            degraded_reasons.append(error.reason)
            return (
                AssistantInfo(status="NOT_CONFIGURED", reason=error.reason),
                intents, updates, conflicts, missing, clarification,
            )
        except AssistTimeout as error:
            degraded_reasons.append(error.reason)
            return (
                AssistantInfo(status="TIMEOUT", reason=error.reason),
                intents, updates, conflicts, missing, clarification,
            )
        except TimeoutError:
            degraded_reasons.append("ASSIST_TIMEOUT")
            return (
                AssistantInfo(status="TIMEOUT", reason="ASSIST_TIMEOUT"),
                intents, updates, conflicts, missing, clarification,
            )
        except AssistUnavailable as error:
            degraded_reasons.append(error.reason)
            return (
                AssistantInfo(status="UNAVAILABLE", reason=error.reason),
                intents, updates, conflicts, missing, clarification,
            )
        except AssistRejected as error:
            degraded_reasons.append("ASSIST_REJECTED")
            return (
                AssistantInfo(
                    status="REJECTED",
                    reason=error.reason,
                    rejected_reasons=[error.reason],
                ),
                intents, updates, conflicts, missing, clarification,
            )
        except Exception as error:
            logger.warning("辅助语义解析异常 error=%s", type(error).__name__)
            degraded_reasons.append("ASSIST_UNAVAILABLE")
            return (
                AssistantInfo(status="UNAVAILABLE", reason="ASSIST_UNAVAILABLE"),
                intents, updates, conflicts, missing, clarification,
            )

        return merge_validated_assist(
            validated, text=text, revision=revision, rules=rules,
            intents=intents, updates=updates, conflicts=conflicts,
            missing=missing, clarification=clarification,
        )


__all__ = ["SemanticService"]
