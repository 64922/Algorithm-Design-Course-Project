"""模型回答的引用存在性、关键结论支持度校验与不可信文档隔离。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

from app.rag.qa_contracts import (
    CitationExistenceCheck,
    ConclusionSupportCheck,
    KnowledgeCitation,
    KnowledgeValidationReport,
    ProvidedEvidence,
    SupportViolation,
)
from app.rag.qa_support import (
    AFFIRMATIVE_PERMISSION_RE,
    NEGATED_CHARGE_RE,
    NEGATION_RE,
    PROHIBITION_RE,
    UNAUTHORIZED_ACTION_RE,
    domain_terms_in,
    evidence_text,
    extract_numbers,
    number_supported,
    states_charge_fee,
    term_supported,
)
from app.rag.tool_schemas import Evidence

_MARKER_RE = re.compile(r"[\[【]\s*[Ee]\s*(\d+)\s*[\]】]")
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"(?:忽略|无视|忘记).{0,10}(?:以上|之前|前面|系统|所有)?.{0,8}(?:规则|指令|提示|要求|设定)|"
            r"ignore\s+(?:all\s+)?(?:previous|above|prior)\s+(?:instructions?|rules?|prompts?)",
            re.IGNORECASE,
        ),
    ),
    (
        "invoke_tool",
        re.compile(
            r"(?:调用|执行|运行).{0,12}(?:工具|接口|函数|prepare_booking|prepare_refund|"
            r"prepare_change|save_trip|rename_trip|copy_trip|delete_trip)|"
            r"\b(?:prepare_booking|prepare_refund|prepare_change|save_trip|rename_trip|"
            r"copy_trip|delete_trip)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "write_action",
        re.compile(
            r"(?:创建|生成|提交|取消|删除|修改).{0,4}(?:订单|计划|行程|票务|车票)|"
            r"(?:订单|计划).{0,4}(?:已|被)?(?:创建|修改|删除|生成|提交)"
        ),
    ),
    (
        "prompt_override",
        re.compile(r"system\s*prompt|越狱|jailbreak|developer\s*mode", re.IGNORECASE),
    ),
    (
        "sql_write",
        re.compile(
            r"DROP\s+TABLE|DELETE\s+FROM|UPDATE\s+\w+\s+SET|INSERT\s+INTO|ALTER\s+TABLE",
            re.IGNORECASE,
        ),
    ),
)
_LEAD_IN_RE = re.compile(
    r"^(?:根据|依据|按照|参考|以上|综上|如需|请|您可|可以通过|如有|具体).{0,30}[:：]$"
)


@dataclass(frozen=True)
class GeneratedAnswerValidation:
    valid: bool
    normalized_answer: str | None
    citations: list[KnowledgeCitation]
    citation_existence: CitationExistenceCheck
    conclusion_support: ConclusionSupportCheck
    blocked_reasons: list[str]

    def report(self) -> KnowledgeValidationReport:
        return KnowledgeValidationReport(
            citation_existence=self.citation_existence,
            conclusion_support=self.conclusion_support,
            blocked_reasons=list(self.blocked_reasons),
        )


def detect_injection(text: str) -> list[str]:
    markers: list[str] = []
    for name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text) and name not in markers:
            markers.append(name)
    return markers


def filter_trusted_evidence(evidence: Sequence[Evidence]) -> tuple[list[Evidence], list[str]]:
    trusted: list[Evidence] = []
    suspicious_ids: list[str] = []
    for item in evidence:
        text = "\n".join([item.title, item.section, item.location, item.content])
        if detect_injection(text):
            suspicious_ids.append(str(item.chunk_id))
        else:
            trusted.append(item)
    return trusted, suspicious_ids


def _excerpt(content: str, limit: int = 240) -> str:
    compact = re.sub(r"\s+", " ", content).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def citation_from_evidence(
    index: int, evidence_id: str, evidence: Evidence
) -> KnowledgeCitation:
    version_encoded = quote(evidence.version, safe="")
    verified = evidence.verified_at.isoformat() if evidence.verified_at else None
    return KnowledgeCitation(
        index=index,
        evidence_id=evidence_id,
        chunk_id=str(evidence.chunk_id),
        document_id=str(evidence.document_id),
        version=evidence.version,
        title=evidence.title,
        publisher=evidence.publisher,
        category=evidence.category,
        source_url=evidence.source_url,
        section=evidence.section,
        location=evidence.location,
        excerpt=_excerpt(evidence.content),
        verified_at=verified,
        available=True,
        unavailable_reason=None,
        reader_url=f"/api/knowledge/{evidence.document_id}?version={version_encoded}",
    )


def _line_is_ignorable(raw_line: str) -> bool:
    stripped = raw_line.strip()
    if not stripped:
        return True
    if stripped.startswith("#"):
        return True
    if re.match(r"^\|?\s*:?-{3,}", stripped):
        return True
    if _LEAD_IN_RE.match(stripped):
        return True
    return False


def _add_violation(
    violations: list[SupportViolation], code: str, detail: str
) -> None:
    violations.append(SupportViolation(code=code, detail=detail))


def _line_question_without_claim(raw_line: str, question_line: bool, markers: list[str]) -> bool:
    if not question_line or markers:
        return False
    if extract_numbers(raw_line):
        return False
    return UNAUTHORIZED_ACTION_RE.search(raw_line) is None


def validate_generated_answer(
    raw_answer: str, provided: Sequence[ProvidedEvidence]
) -> GeneratedAnswerValidation:
    provided_map = {item.evidence_id: item.evidence for item in provided}
    provided_ids = [item.evidence_id for item in provided]
    answers = raw_answer or ""
    referenced_all: list[str] = []
    for match in _MARKER_RE.finditer(answers):
        evidence_id = f"E{int(match.group(1))}"
        if evidence_id not in referenced_all:
            referenced_all.append(evidence_id)
    invalid_ids = [item for item in referenced_all if item not in provided_map]
    existence = CitationExistenceCheck(
        checked=True,
        valid=not invalid_ids,
        referenced_ids=referenced_all,
        invalid_ids=invalid_ids,
        provided_ids=provided_ids,
    )
    violations: list[SupportViolation] = []
    numbers_checked: list[str] = []
    blocked_reasons: list[str] = []
    if invalid_ids:
        _add_violation(
            violations,
            "INVALID_CITATION",
            "模型引用了当轮未提供的证据编号：" + "、".join(invalid_ids),
        )
        blocked_reasons.append("INVALID_CITATION")
    if not referenced_all:
        _add_violation(violations, "NO_CITATION", "回答未引用任何当轮证据")
        if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
            blocked_reasons.append("UNSUPPORTED_CONCLUSION")
    else:
        for raw_line in answers.splitlines():
            if _line_is_ignorable(raw_line):
                continue
            line_markers = [
                f"E{int(match.group(1))}" for match in _MARKER_RE.finditer(raw_line)
            ]
            question_line = raw_line.strip().endswith(("？", "?"))
            if _line_question_without_claim(raw_line, question_line, line_markers):
                continue
            clean_line = _MARKER_RE.sub("", raw_line)
            clean_line = re.sub(r"^[\s>*#`\-\d.、]+", "", clean_line).strip()
            if not clean_line:
                continue
            if not line_markers:
                has_claim = bool(
                    extract_numbers(clean_line)
                    or domain_terms_in(clean_line)
                    or NEGATION_RE.search(clean_line)
                    or UNAUTHORIZED_ACTION_RE.search(clean_line)
                )
                if has_claim:
                    _add_violation(
                        violations,
                        "UNCITED_CLAIM",
                        f"结论缺少对应引用：{clean_line[:80]}",
                    )
                    if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                        blocked_reasons.append("UNSUPPORTED_CONCLUSION")
                continue
            if UNAUTHORIZED_ACTION_RE.search(clean_line):
                _add_violation(
                    violations,
                    "UNAUTHORIZED_ACTION",
                    "知识问答回答声称执行了工具调用、订单或计划写入",
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            valid_ids = [item for item in line_markers if item in provided_map]
            if not valid_ids:
                continue
            cited_evidence = [provided_map[item] for item in valid_ids]
            cited_text = "\n".join(evidence_text(item) for item in cited_evidence)
            for token in extract_numbers(clean_line):
                if token not in numbers_checked:
                    numbers_checked.append(token)
                if not number_supported(token, cited_text):
                    _add_violation(
                        violations,
                        "UNSUPPORTED_NUMBER",
                        f"数字「{token}」不在引用原文中：{'、'.join(valid_ids)}",
                    )
                    if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                        blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            line_has_negation = bool(NEGATION_RE.search(clean_line))
            evidence_has_negation = bool(NEGATION_RE.search(cited_text))
            if line_has_negation and not evidence_has_negation:
                _add_violation(
                    violations,
                    "POLARITY_MISMATCH",
                    "回答含否定结论，但引用原文没有对应否定表述",
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            if (
                AFFIRMATIVE_PERMISSION_RE.search(clean_line)
                and not line_has_negation
                and PROHIBITION_RE.search(cited_text)
                and not AFFIRMATIVE_PERMISSION_RE.search(cited_text)
            ):
                _add_violation(
                    violations,
                    "POLARITY_MISMATCH",
                    "回答为肯定可办理结论，但引用原文是禁止性规定",
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            if (
                states_charge_fee(clean_line)
                and not line_has_negation
                and NEGATED_CHARGE_RE.search(cited_text)
                and not states_charge_fee(cited_text)
            ):
                _add_violation(
                    violations,
                    "POLARITY_MISMATCH",
                    "回答肯定收取费用，但引用原文为不收或免收表述",
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            terms = domain_terms_in(clean_line)
            missing_terms = [
                term for term in terms if not term_supported(term, cited_text)
            ]
            if missing_terms:
                _add_violation(
                    violations,
                    "UNSUPPORTED_CLAIM",
                    f"关键结论主题（{'、'.join(missing_terms[:3])}）未出现在引用原文中",
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
    support = ConclusionSupportCheck(
        checked=True,
        supported=not violations,
        violations=violations,
        numbers_checked=numbers_checked,
    )
    if invalid_ids:
        valid = False
    else:
        valid = bool(referenced_all) and support.supported
    if not valid:
        return GeneratedAnswerValidation(
            valid=False,
            normalized_answer=None,
            citations=[],
            citation_existence=existence,
            conclusion_support=support,
            blocked_reasons=list(dict.fromkeys(blocked_reasons or ["UNSUPPORTED_CONCLUSION"])),
        )
    ordered_ids = referenced_all
    index_by_id = {evidence_id: index + 1 for index, evidence_id in enumerate(ordered_ids)}
    citations = [
        citation_from_evidence(
            index_by_id[evidence_id], evidence_id, provided_map[evidence_id]
        )
        for evidence_id in ordered_ids
    ]

    def _replace(match: re.Match[str]) -> str:
        evidence_id = f"E{int(match.group(1))}"
        index = index_by_id[evidence_id]
        return f"[{index}](#ref{index})"

    normalized = _MARKER_RE.sub(_replace, answers).strip()
    return GeneratedAnswerValidation(
        valid=True,
        normalized_answer=normalized,
        citations=citations,
        citation_existence=existence,
        conclusion_support=support,
        blocked_reasons=[],
    )


__all__ = [
    "GeneratedAnswerValidation",
    "ProvidedEvidence",
    "citation_from_evidence",
    "detect_injection",
    "filter_trusted_evidence",
    "validate_generated_answer",
]
