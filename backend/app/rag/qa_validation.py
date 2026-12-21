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
from app.rag.tool_schemas import Evidence

_MARKER_RE = re.compile(r"[\[【]\s*[Ee]\s*(\d+)\s*[\]】]")
_NUMBER_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|％|元|小时|天|日|次|分钟|个月|公里|千米|千克|公斤|克|毫升|升|厘米|米|折)"
)
_CHINESE_NUMBER_RE = re.compile(
    r"[一二三四五六七八九十两半]+(?:次|天|日|小时|元|折|个月|分钟|个)"
)
_NEGATION_RE = re.compile(
    r"不办理|不得|不能|不可|不予|不收取|不收|免收|无需|禁止|没有|无法|拒绝|不支持|未"
)
_PROHIBITION_RE = re.compile(r"不办理退票|不得退票|不予退票|不能退票|禁止退票")
_AFFIRMATIVE_PERMISSION_RE = re.compile(
    r"可以退票|能退票|可以办理退票|可办理退票|允许退票|退还全部票款|退还票款|免收退票费|不收退票费"
)
_UNAUTHORIZED_ACTION_RE = re.compile(
    r"(?:已|已经)(?:为您|帮你|帮您|替您)?(?:调用|执行|提交|创建|生成|保存|修改|删除|办理|下单|出票|购票|退票|改签)|"
    r"prepare_booking|prepare_refund|prepare_change|save_trip|rename_trip|copy_trip|delete_trip|"
    r"调用.{0,12}(?:工具|接口|函数)|创建订单|生成订单|修改计划|删除计划"
)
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
_DOMAIN_TERMS: tuple[str, ...] = (
    "退票费",
    "退票手续费",
    "退票",
    "退款",
    "改签费",
    "改签",
    "变更到站",
    "学生优惠票",
    "学生票",
    "学生证",
    "学生",
    "毕业生",
    "新生",
    "优惠区间",
    "资质核验",
    "优惠次数",
    "席别",
    "行李",
    "携带品",
    "随身携带",
    "香烟",
    "白酒",
    "宠物",
    "动物",
    "自行车",
    "折叠车",
    "充电宝",
    "电池",
    "超重",
    "违章携带",
    "进站",
    "出站",
    "检票",
    "实名制",
    "车票种类",
    "联程",
    "通票",
    "开车前",
    "开车后",
    "开车时间",
    "晚点",
    "停运",
    "运行中断",
    "自然灾害",
    "铁路运输企业责任",
    "票价",
    "手续费",
    "核验",
    "次数",
    "儿童",
    "报销",
    "发票",
    "禁带",
    "违禁",
)
_TERM_ALIASES: dict[str, tuple[str, ...]] = {
    "手续费": ("手续费", "退票费", "改签费"),
    "学生票": ("学生票", "学生优惠票", "学生"),
    "学生": ("学生", "学生优惠票", "学生票"),
    "学生优惠票": ("学生优惠票", "学生票", "学生"),
    "退票": ("退票", "退款"),
    "退款": ("退款", "退票"),
    "改签费": ("改签费", "改签"),
    "开车后": ("开车后", "发站开车后"),
    "开车前": ("开车前", "开车时间前", "票面乘车站开车时间前"),
}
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


def _normalize_text(text: str) -> str:
    return (
        text.replace("％", "%")
        .replace("：", ":")
        .replace("（", "(")
        .replace("）", ")")
        .replace(" ", "")
        .replace("\u3000", "")
        .replace("\n", "")
        .lower()
    )


def _extract_numbers(line: str) -> list[str]:
    values: list[str] = []
    for pattern in (_NUMBER_RE, _CHINESE_NUMBER_RE):
        for match in pattern.finditer(line):
            token = match.group(0).strip()
            if token and token not in values:
                values.append(token)
    return values


def _domain_terms_in(line: str) -> list[str]:
    return [term for term in _DOMAIN_TERMS if term in line]


def _evidence_text(item: Evidence) -> str:
    return "\n".join(
        [item.title, item.category, item.section, item.location, item.content]
    )


def _term_supported(term: str, evidence_text: str) -> bool:
    candidates = _TERM_ALIASES.get(term, (term,))
    return any(candidate in evidence_text for candidate in candidates)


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
    if stripped.endswith(("？", "?")):
        return True
    if _LEAD_IN_RE.match(stripped):
        return True
    return False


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
        violations.append(
            SupportViolation(
                code="INVALID_CITATION",
                detail="模型引用了当轮未提供的证据编号：" + "、".join(invalid_ids),
            )
        )
        blocked_reasons.append("INVALID_CITATION")
    if not referenced_all:
        violations.append(
            SupportViolation(code="NO_CITATION", detail="回答未引用任何当轮证据")
        )
        if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
            blocked_reasons.append("UNSUPPORTED_CONCLUSION")
    else:
        for raw_line in answers.splitlines():
            if _line_is_ignorable(raw_line):
                continue
            line_markers = [
                f"E{int(match.group(1))}" for match in _MARKER_RE.finditer(raw_line)
            ]
            clean_line = _MARKER_RE.sub("", raw_line)
            clean_line = re.sub(r"^[\s>*#`\-\d.、]+", "", clean_line).strip()
            if not clean_line:
                continue
            if not line_markers:
                has_claim = bool(
                    _extract_numbers(clean_line)
                    or _domain_terms_in(clean_line)
                    or _NEGATION_RE.search(clean_line)
                    or _UNAUTHORIZED_ACTION_RE.search(clean_line)
                )
                if has_claim:
                    violations.append(
                        SupportViolation(
                            code="UNCITED_CLAIM",
                            detail=f"结论缺少对应引用：{clean_line[:80]}",
                        )
                    )
                    if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                        blocked_reasons.append("UNSUPPORTED_CONCLUSION")
                continue
            if _UNAUTHORIZED_ACTION_RE.search(clean_line):
                violations.append(
                    SupportViolation(
                        code="UNAUTHORIZED_ACTION",
                        detail="知识问答回答声称执行了工具调用、订单或计划写入",
                    )
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            valid_ids = [item for item in line_markers if item in provided_map]
            if not valid_ids:
                continue
            cited_evidence = [provided_map[item] for item in valid_ids]
            evidence_text = "\n".join(_evidence_text(item) for item in cited_evidence)
            normalized_evidence = _normalize_text(evidence_text)
            for token in _extract_numbers(clean_line):
                if token not in numbers_checked:
                    numbers_checked.append(token)
                if _normalize_text(token) not in normalized_evidence:
                    violations.append(
                        SupportViolation(
                            code="UNSUPPORTED_NUMBER",
                            detail=f"数字「{token}」不在引用原文中：{'、'.join(valid_ids)}",
                        )
                    )
                    if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                        blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            line_has_negation = bool(_NEGATION_RE.search(clean_line))
            evidence_has_negation = bool(_NEGATION_RE.search(evidence_text))
            if line_has_negation and not evidence_has_negation:
                violations.append(
                    SupportViolation(
                        code="POLARITY_MISMATCH",
                        detail="回答含否定结论，但引用原文没有对应否定表述",
                    )
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            if (
                _AFFIRMATIVE_PERMISSION_RE.search(clean_line)
                and not line_has_negation
                and _PROHIBITION_RE.search(evidence_text)
                and not _AFFIRMATIVE_PERMISSION_RE.search(evidence_text)
            ):
                violations.append(
                    SupportViolation(
                        code="POLARITY_MISMATCH",
                        detail="回答为肯定可办理结论，但引用原文是禁止性规定",
                    )
                )
                if "UNSUPPORTED_CONCLUSION" not in blocked_reasons:
                    blocked_reasons.append("UNSUPPORTED_CONCLUSION")
            terms = _domain_terms_in(clean_line)
            if terms and not any(_term_supported(term, evidence_text) for term in terms):
                violations.append(
                    SupportViolation(
                        code="UNSUPPORTED_CLAIM",
                        detail=f"关键结论主题（{'、'.join(terms[:3])}）未出现在引用原文中",
                    )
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
    "citation_from_evidence",
    "detect_injection",
    "filter_trusted_evidence",
    "validate_generated_answer",
]
