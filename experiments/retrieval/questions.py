"""固定 30 题人工核对检索评测集：加载、官方语料引用解析与隔离划分校验。"""

from __future__ import annotations

import json
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.rag.schema import DEFAULT_SOURCE_DIR, chunk_id_for, document_id_for  # noqa: E402

DEFAULT_QUESTIONS_PATH = Path(__file__).resolve().with_name("questions.json")
SCHEMA_VERSION = "railmind-rag-eval-questions-v1"

CATEGORIES: tuple[str, ...] = (
    "exact_term",
    "colloquial",
    "follow_up",
    "confusable_clause",
    "no_evidence",
)
SPLITS: tuple[str, ...] = ("calibration", "final")
EXPECTED_TOTAL = 30
EXPECTED_PER_CATEGORY = 6
EXPECTED_PER_SPLIT_PER_CATEGORY = 3


class QuestionValidationError(ValueError):
    """题集文件、证据引用或划分不满足固定评测契约。"""


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_key: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=128)
    chunk_key: str = Field(min_length=1, max_length=128)
    location: str = Field(min_length=1, max_length=256)
    chunk_id: uuid.UUID | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.document_key, self.version, self.chunk_key)

    @field_validator("document_key", "version", "chunk_key", "location")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("证据引用字段不能为空")
        return value


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    category: Literal[
        "exact_term", "colloquial", "follow_up", "confusable_clause", "no_evidence"
    ]
    split: Literal["calibration", "final"]
    question: str = Field(min_length=1, max_length=2000)
    history: list[str] = Field(default_factory=list)
    resolved_query: str = Field(min_length=1, max_length=2000)
    conditions: dict[str, str] = Field(default_factory=dict)
    expected_behavior: Literal["answer", "clarify", "refuse"]
    expected_status: Literal["SUCCESS", "NEEDS_INPUT", "NO_RESULT"]
    expected_sufficiency: Literal["SUFFICIENT", "NEEDS_CLARIFICATION", "CONFLICT", "NONE"]
    expected_missing_fields: list[str] = Field(default_factory=list)
    expected_conclusion: str = Field(min_length=1, max_length=2000)
    acceptable_evidence: list[EvidenceRef] = Field(default_factory=list)
    required_evidence_groups: list[list[EvidenceRef]] = Field(default_factory=list)
    expected_expansion_groups: list[list[EvidenceRef]] = Field(default_factory=list)

    @field_validator("question", "resolved_query", "expected_conclusion")
    @classmethod
    def _non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("问题、补全问题或预期结论不能为空")
        return value

    @field_validator("history")
    @classmethod
    def _clean_history(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("必要历史记录不能包含空消息")
        return value

    @field_validator("conditions")
    @classmethod
    def _clean_conditions(cls, value: dict[str, str]) -> dict[str, str]:
        for key, item in value.items():
            if not key.strip() or not item.strip():
                raise ValueError("补全条件的键和值不能为空")
        return value

    @model_validator(mode="after")
    def _validate_behavior(self) -> Question:
        if self.category == "follow_up" and not self.history:
            raise ValueError(f"追问 {self.id} 必须记录必要历史")
        if self.category == "no_evidence":
            if (
                self.expected_behavior != "refuse"
                or self.expected_status != "NO_RESULT"
                or self.expected_sufficiency != "NONE"
                or self.acceptable_evidence
                or self.required_evidence_groups
                or self.expected_expansion_groups
            ):
                raise ValueError(f"无依据题 {self.id} 必须要求拒答且不声明证据")
            return self
        if self.expected_behavior == "refuse":
            raise ValueError(f"有依据题 {self.id} 不能期望拒答")
        if not self.acceptable_evidence or not self.required_evidence_groups:
            raise ValueError(f"有依据题 {self.id} 必须声明可接受和必要证据")
        acceptable_keys = [ref.key for ref in self.acceptable_evidence]
        if len(set(acceptable_keys)) != len(acceptable_keys):
            raise ValueError(f"题 {self.id} 的可接受证据重复")
        acceptable_set = set(acceptable_keys)
        for group in self.required_evidence_groups:
            if not group:
                raise ValueError(f"题 {self.id} 的必要证据组不能为空")
            group_keys = [ref.key for ref in group]
            if len(set(group_keys)) != len(group_keys):
                raise ValueError(f"题 {self.id} 的必要证据组内引用重复")
            if not set(group_keys) <= acceptable_set:
                raise ValueError(f"题 {self.id} 的必要证据必须包含在可接受证据内")
        for group in self.expected_expansion_groups:
            if not group:
                raise ValueError(f"题 {self.id} 的扩展证据组不能为空")
        if self.expected_behavior == "answer":
            if self.expected_status != "SUCCESS" or self.expected_sufficiency != "SUFFICIENT":
                raise ValueError(f"题 {self.id} 的作答期望与状态/充分性不一致")
        if self.expected_behavior == "clarify":
            if self.expected_status != "NEEDS_INPUT" or self.expected_sufficiency not in (
                "CONFLICT",
                "NEEDS_CLARIFICATION",
            ):
                raise ValueError(f"题 {self.id} 的澄清期望与状态/充分性不一致")
            if not self.expected_missing_fields:
                raise ValueError(f"题 {self.id} 的澄清期望必须声明缺失字段")
        return self

    def all_refs(self) -> list[EvidenceRef]:
        refs: list[EvidenceRef] = []
        seen: set[tuple[str, str, str]] = set()
        for ref in self.acceptable_evidence:
            if ref.key not in seen:
                seen.add(ref.key)
                refs.append(ref)
        for group in (*self.required_evidence_groups, *self.expected_expansion_groups):
            for ref in group:
                if ref.key not in seen:
                    seen.add(ref.key)
                    refs.append(ref)
        return refs


@dataclass(frozen=True)
class ResolvedRef:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_key: str
    source_url: str
    title: str
    version: str
    chunk_key: str
    position: int
    location: str
    category: str


@dataclass(frozen=True)
class QuestionSet:
    questions: tuple[Question, ...]
    refs_by_chunk_id: dict[uuid.UUID, ResolvedRef]

    @property
    def by_id(self) -> dict[str, Question]:
        return {item.id: item for item in self.questions}

    def resolve(self, ref: EvidenceRef) -> ResolvedRef:
        if ref.chunk_id is None:
            raise QuestionValidationError(f"证据引用尚未解析：{ref.key}")
        return self.refs_by_chunk_id[ref.chunk_id]


@dataclass(frozen=True)
class _OfficialChunk:
    document_key: str
    source_url: str
    title: str
    version: str
    category: str
    chunk_key: str
    position: int
    location: str
    document_id: uuid.UUID
    chunk_id: uuid.UUID


def _load_official_chunks(
    knowledge_dir: Path,
) -> tuple[dict[str, dict[str, object]], dict[tuple[str, str], _OfficialChunk]]:
    catalog_path = knowledge_dir / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if not isinstance(catalog, dict) or not isinstance(catalog.get("documents"), list):
        raise QuestionValidationError("官方知识清单格式不合法")
    documents: dict[str, dict[str, object]] = {}
    chunks: dict[tuple[str, str], _OfficialChunk] = {}
    for raw_document in catalog["documents"]:
        if not isinstance(raw_document, dict):
            raise QuestionValidationError("官方知识清单文档格式不合法")
        document = dict(raw_document)
        document_key = str(document.get("id", ""))
        if not document_key or document_key in documents:
            raise QuestionValidationError("官方知识清单文档标识缺失或重复")
        documents[document_key] = document
        file_value = document.get("file")
        if not isinstance(file_value, str) or not file_value:
            continue
        chunk_file = json.loads((knowledge_dir / file_value).read_text(encoding="utf-8"))
        document_id = document_id_for(str(document["source_url"]), str(document["version"]))
        for raw_chunk in chunk_file.get("chunks", []):
            position = int(raw_chunk["position"])
            chunk_id = chunk_id_for(document_id, position)
            official = _OfficialChunk(
                document_key=document_key,
                source_url=str(document["source_url"]),
                title=str(document["title"]),
                version=str(document["version"]),
                category=str(document["category"]),
                chunk_key=str(raw_chunk["key"]),
                position=position,
                location=str(raw_chunk["location"]),
                document_id=document_id,
                chunk_id=chunk_id,
            )
            key = (document_key, official.chunk_key)
            if key in chunks:
                raise QuestionValidationError(f"官方片段 key 重复：{key}")
            chunks[key] = official
    return documents, chunks


def load_questions(
    path: Path = DEFAULT_QUESTIONS_PATH,
    *,
    knowledge_dir: Path = DEFAULT_SOURCE_DIR,
    enforce_counts: bool = True,
) -> QuestionSet:
    """读取并校验题集，把所有证据引用解析为官方语料的确定性片段 ID。"""

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise QuestionValidationError(f"题集文件不可读：{error}") from error
    if not isinstance(raw, dict):
        raise QuestionValidationError("题集顶层必须是 JSON 对象")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise QuestionValidationError("题集 schema_version 不匹配")
    raw_questions = raw.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise QuestionValidationError("题集缺少问题列表")

    documents, official_chunks = _load_official_chunks(Path(knowledge_dir))
    resolved_by_chunk_id: dict[uuid.UUID, ResolvedRef] = {}

    def resolve_ref(ref: EvidenceRef) -> EvidenceRef:
        document = documents.get(ref.document_key)
        if document is None:
            raise QuestionValidationError(f"未知官方文档标识：{ref.document_key}")
        if document.get("enabled") is not True or not document.get("verified_at"):
            raise QuestionValidationError(f"证据引用指向未启用或未核验文档：{ref.document_key}")
        if str(document.get("version")) != ref.version:
            raise QuestionValidationError(
                f"证据引用的版本与固定语料不一致：{ref.document_key}:{ref.version}"
            )
        official = official_chunks.get((ref.document_key, ref.chunk_key))
        if official is None:
            raise QuestionValidationError(
                f"未知官方片段：{ref.document_key}:{ref.chunk_key}"
            )
        if official.location != ref.location:
            raise QuestionValidationError(
                f"证据引用位置与官方语料不一致：{ref.document_key}:{ref.chunk_key}"
            )
        resolved_by_chunk_id[official.chunk_id] = ResolvedRef(
            chunk_id=official.chunk_id,
            document_id=official.document_id,
            document_key=official.document_key,
            source_url=official.source_url,
            title=official.title,
            version=official.version,
            chunk_key=official.chunk_key,
            position=official.position,
            location=official.location,
            category=official.category,
        )
        return ref.model_copy(update={"chunk_id": official.chunk_id})

    questions: list[Question] = []
    seen_ids: set[str] = set()
    for index, raw_question in enumerate(raw_questions, start=1):
        if not isinstance(raw_question, dict):
            raise QuestionValidationError(f"第 {index} 题必须是 JSON 对象")
        payload = dict(raw_question)
        try:
            question = Question.model_validate(payload)
        except ValidationError as error:
            raise QuestionValidationError(f"第 {index} 题格式不合法：{error}") from error

        def resolve_group(groups: Sequence[Sequence[EvidenceRef]]) -> list[list[EvidenceRef]]:
            return [[resolve_ref(ref) for ref in group] for group in groups]

        try:
            updated = question.model_copy(
                update={
                    "acceptable_evidence": [
                        resolve_ref(ref) for ref in question.acceptable_evidence
                    ],
                    "required_evidence_groups": resolve_group(
                        question.required_evidence_groups
                    ),
                    "expected_expansion_groups": resolve_group(
                        question.expected_expansion_groups
                    ),
                }
            )
            updated = Question.model_validate(updated.model_dump())
        except ValidationError as error:
            raise QuestionValidationError(f"第 {index} 题证据解析失败：{error}") from error
        if updated.id in seen_ids:
            raise QuestionValidationError(f"题目标识重复：{updated.id}")
        seen_ids.add(updated.id)
        questions.append(updated)

    if enforce_counts:
        if len(questions) != EXPECTED_TOTAL:
            raise QuestionValidationError(f"固定题集必须为 {EXPECTED_TOTAL} 题")
        for category in CATEGORIES:
            category_items = [item for item in questions if item.category == category]
            if len(category_items) != EXPECTED_PER_CATEGORY:
                raise QuestionValidationError(
                    f"类别 {category} 必须为 {EXPECTED_PER_CATEGORY} 题"
                )
            for split in SPLITS:
                split_count = sum(1 for item in category_items if item.split == split)
                if split_count != EXPECTED_PER_SPLIT_PER_CATEGORY:
                    raise QuestionValidationError(
                        f"类别 {category} 的 {split} 划分必须为 "
                        f"{EXPECTED_PER_SPLIT_PER_CATEGORY} 题"
                    )
    return QuestionSet(
        questions=tuple(questions),
        refs_by_chunk_id=resolved_by_chunk_id,
    )


__all__ = [
    "CATEGORIES",
    "DEFAULT_QUESTIONS_PATH",
    "EXPECTED_TOTAL",
    "Question",
    "QuestionSet",
    "QuestionValidationError",
    "ResolvedRef",
    "SCHEMA_VERSION",
    "SPLITS",
    "load_questions",
]
