"""实验室只读响应模型：严格字段，未知字段拒绝，缺失值保持 null。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

RetrievalMode = Literal[
    "REAL",
    "DEGRADED",
    "DEGRADED_RRF_FALLBACK",
    "NO_EVIDENCE",
    "NEEDS_CLARIFICATION",
    "UNAVAILABLE",
    "FAILED",
]


class ExperimentResources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    latency: JsonValue = None
    memory: JsonValue = None
    models: JsonValue = None
    environment: JsonValue = None


class ExperimentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    experiment_group: str
    label: str
    name: str
    description: str | None = None
    status: str
    schema_version: str
    created_at: str
    artifact_path: str
    artifact_files: list[str] = Field(default_factory=list)
    version: str | None = None
    seed: int | None = None
    sample_count: int | None = None
    denominators: dict[str, int | float] = Field(default_factory=dict)
    config: dict[str, JsonValue] = Field(default_factory=dict)
    metrics: dict[str, JsonValue] = Field(default_factory=dict)
    resources: ExperimentResources = Field(default_factory=ExperimentResources)


class ExperimentDiagnostic(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    path: str | None = None
    experiment_id: str | None = None
    message: str


class ExperimentListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ExperimentSummary]
    diagnostics: list[ExperimentDiagnostic]


class CounterexampleItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    id: str | None = None
    title: str
    input: str | None = None
    expected: str | None = None
    predicted: str | None = None
    note: str | None = None


class CounterexamplePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[CounterexampleItem]
    total: int
    limit: int
    offset: int
    source: str | None = None
    available: bool
    reason: str | None = None


class ExperimentDetail(ExperimentSummary):
    model_config = ConfigDict(extra="forbid")

    counterexamples: CounterexamplePage


class TokenUsageView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class TraceTaskView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    tool: str
    display_text: str
    depends_on: list[str] = Field(default_factory=list)
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: float | None = None
    error_code: str | None = None
    error_type: str | None = None
    blocked_by: list[str] = Field(default_factory=list)
    result_status: str | None = None
    item_count: int | None = None
    degraded: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    usage: TokenUsageView | None = None


class TraceRunView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    question: str | None = None
    status: str
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: float | None = None
    token_usage: TokenUsageView | None = None
    error_code: str | None = None
    tasks: list[TraceTaskView] = Field(default_factory=list)


class ConversationTraceResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    available: bool
    reason: str | None = None
    run: TraceRunView | None = None


class NlpModelView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    execution: Literal["PREDICTED", "NOT_RUN", "DEGRADED"]
    reason: str | None = None
    device: str | None = None
    latency_ms: float | None = None
    artifact_version: str | None = None
    ran: bool
    degraded: bool


class NlpAssistantView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    reason: str | None = None
    applied_fields: list[str] = Field(default_factory=list)
    rejected_reasons: list[str] = Field(default_factory=list)


class NlpEntityView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    text: str


class NlpSlotView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: str
    field: str
    value: JsonValue
    raw_text: str = ""
    start: int | None = None
    end: int | None = None
    source: str
    proposed_by: str
    object_key: str
    target: dict[str, JsonValue] = Field(default_factory=dict)
    revision: int


class NlpStateDiffView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_key: str
    field: str
    op: str
    previous_value: JsonValue = None
    current_value: JsonValue = None
    changed: bool
    source: str | None = None
    raw_text: str = ""
    start: int | None = None
    end: int | None = None


class NlpConflictView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    fields: list[str] = Field(default_factory=list)


class RetrievalHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    score: float


class RetrievalRrfHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    rrf_score: float
    bm25_rank: int | None = None
    vector_rank: int | None = None


class RetrievalRerankHitView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk_id: str
    score: float
    rrf_rank: int = Field(ge=1)


class RetrievalTraceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bm25: list[RetrievalHitView] = Field(default_factory=list)
    vector: list[RetrievalHitView] = Field(default_factory=list)
    rrf: list[RetrievalRrfHitView] = Field(default_factory=list)
    rerank: list[RetrievalRerankHitView] | None = None
    reranked: bool = False
    final_chunk_ids: list[str] = Field(default_factory=list)


class RetrievalTimingsView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lexical_ms: float = Field(ge=0.0)
    vector_ms: float = Field(ge=0.0)
    fusion_ms: float = Field(ge=0.0)
    rerank_ms: float = Field(ge=0.0)
    expansion_ms: float = Field(ge=0.0)
    total_ms: float = Field(ge=0.0)


class RetrievalConflictView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_ids: list[str] = Field(default_factory=list)
    reason: str


class RetrievalSufficiencyView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    level: str
    sufficient: bool
    requires_clarification: bool
    missing_fields: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    conflicts: list[RetrievalConflictView] = Field(default_factory=list)
    official_lookup_url: str


class RetrievalEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    document_id: str
    version: str
    title: str
    publisher: str
    category: str
    source_url: str
    section: str
    location: str
    excerpt: str
    verified_at: str | None = None
    verification_status: str
    rank: int = Field(ge=1)
    rank_source: str
    rrf_rank: int | None = None
    bm25_rank: int | None = None
    vector_rank: int | None = None
    rerank_score: float | None = None
    expanded_from: str | None = None
    expansion_reason: str | None = None
    elapsed_ms: float = Field(ge=0.0)


class RetrievalErrorView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool


class RetrievalAnalysisSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    mode: RetrievalMode
    degraded: bool
    degraded_reasons: list[str] = Field(default_factory=list)
    reranked: bool = False
    original_query: str
    resolved_query: str
    conditions: dict[str, str] = Field(default_factory=dict)
    category: str | None = None
    index_generation: str | None = None
    embedding_model: str | None = None
    queried_at: str | None = None
    timings_ms: RetrievalTimingsView | None = None
    sufficiency: RetrievalSufficiencyView | None = None
    trace: RetrievalTraceView | None = None
    evidence: list[RetrievalEvidenceView] = Field(default_factory=list)
    error: RetrievalErrorView | None = None
    run_id: str | None = None


class RetrievalReadResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str
    run_id: str | None = None
    available: bool
    reason: str | None = None
    analysis: RetrievalAnalysisSnapshot | None = None


class RetrievalSearchResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    analysis: RetrievalAnalysisSnapshot


class NlpParseView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    session_time: str
    timezone: str
    mode: Literal["PREDICTED", "RULE_ONLY", "DEGRADED"]
    real_prediction: bool
    rule_demo: bool
    model: NlpModelView
    assistant: NlpAssistantView
    degraded: bool
    degraded_reasons: list[str]
    business_intents: list[str]
    model_intents: list[str]
    confidences: dict[str, float] | None = None
    thresholds: dict[str, float] | None = None
    entities: list[NlpEntityView]
    slots: list[NlpSlotView]
    missing_fields: list[str]
    next_question_fields: list[str]
    clarification_fields: list[str]
    conflicts: list[NlpConflictView]
    applied: bool
    state_diff: list[NlpStateDiffView]
    previous_state_available: bool
    truncated: bool = False
