// 算法实验室只读协议解析：严格字段校验、camelCase 转换、可注入 fetch。
import {arr, bool, int, invalid, keys as checkKeys, nint, nstr, num, obj, oneOf, str} from './canvasJson'
import type {JsonObject} from './canvasJson'

export type ExperimentDiagnostic = {
  code: string
  path: string | null
  experimentId: string | null
  message: string
}

export type ExperimentResources = {
  latency: unknown
  memory: unknown
  models: unknown
  environment: unknown
}

export type ExperimentItem = {
  experimentId: string
  experimentGroup: string
  label: string
  name: string
  description: string | null
  status: string
  schemaVersion: string
  createdAt: string
  artifactPath: string
  artifactFiles: string[]
  version: string | null
  seed: number | null
  sampleCount: number | null
  denominators: Record<string, number>
  config: JsonObject
  metrics: JsonObject
  resources: ExperimentResources
}

export type CounterexampleItem = {
  kind: string
  id: string | null
  title: string
  input: string | null
  expected: string | null
  predicted: string | null
  note: string | null
}

export type CounterexamplePage = {
  items: CounterexampleItem[]
  total: number
  limit: number
  offset: number
  source: string | null
  available: boolean
  reason: string | null
}

export type ExperimentDetail = ExperimentItem & {counterexamples: CounterexamplePage}

const SUMMARY_KEYS = [
  'experiment_id', 'experiment_group', 'label', 'name', 'description', 'status',
  'schema_version', 'created_at', 'artifact_path', 'artifact_files', 'version',
  'seed', 'sample_count', 'denominators', 'config', 'metrics', 'resources',
] as const

function exact(raw: JsonObject, allowed: readonly string[], label: string): void {
  checkKeys(raw, allowed, label)
  for (const key of allowed) {
    if (!(key in raw)) throw invalid(`服务返回${label}缺少字段 ${key}`)
  }
}

function nnum(value: unknown, label: string): number | null {
  if (value === null || value === undefined) return null
  return num(value, label)
}

function jsonObject(value: unknown, label: string): JsonObject {
  const raw = obj(value, label)
  for (const key of Object.keys(raw)) {
    const item = raw[key]
    if (item !== null && typeof item === 'object' && !Array.isArray(item)) {
      jsonObject(item, `${label}.${key}`)
    }
  }
  return raw
}

function stringMap(value: unknown, label: string): Record<string, number> {
  const raw = obj(value, label)
  const result: Record<string, number> = {}
  for (const [key, item] of Object.entries(raw)) {
    result[key] = num(item, `${label}.${key}`)
  }
  return result
}

function numberOrNullMap(value: unknown, label: string): Record<string, number> | null {
  if (value === null || value === undefined) return null
  const raw = obj(value, label)
  const result: Record<string, number> = {}
  for (const [key, item] of Object.entries(raw)) {
    result[key] = num(item, `${label}.${key}`)
  }
  return result
}

function parseResources(value: unknown): ExperimentResources {
  const raw = obj(value, '实验资源')
  exact(raw, ['latency', 'memory', 'models', 'environment'], '实验资源')
  return {
    latency: raw.latency,
    memory: raw.memory,
    models: raw.models,
    environment: raw.environment,
  }
}

function parseSummaryFields(raw: JsonObject): ExperimentItem {
  const files = arr(raw.artifact_files, 'artifact_files').map(item => str(item, 'artifact_files'))
  return {
    experimentId: str(raw.experiment_id, 'experiment_id'),
    experimentGroup: str(raw.experiment_group, 'experiment_group'),
    label: str(raw.label, 'label'),
    name: str(raw.name, 'name'),
    description: nstr(raw.description, 'description'),
    status: str(raw.status, 'status'),
    schemaVersion: str(raw.schema_version, 'schema_version'),
    createdAt: str(raw.created_at, 'created_at'),
    artifactPath: str(raw.artifact_path, 'artifact_path'),
    artifactFiles: files,
    version: nstr(raw.version, 'version'),
    seed: nint(raw.seed, 'seed'),
    sampleCount: nint(raw.sample_count, 'sample_count', 0),
    denominators: stringMap(raw.denominators, 'denominators'),
    config: jsonObject(raw.config, 'config'),
    metrics: jsonObject(raw.metrics, 'metrics'),
    resources: parseResources(raw.resources),
  }
}

export function parseExperimentSummary(value: unknown): ExperimentItem {
  const raw = obj(value, '实验记录')
  exact(raw, SUMMARY_KEYS, '实验记录')
  return parseSummaryFields(raw)
}

function parseDiagnostic(value: unknown): ExperimentDiagnostic {
  const raw = obj(value, '实验诊断')
  exact(raw, ['code', 'path', 'experiment_id', 'message'], '实验诊断')
  return {
    code: str(raw.code, 'code'),
    path: nstr(raw.path, 'path'),
    experimentId: nstr(raw.experiment_id, 'experiment_id'),
    message: str(raw.message, 'message'),
  }
}

export function parseExperimentList(value: unknown): {
  items: ExperimentItem[]
  diagnostics: ExperimentDiagnostic[]
} {
  const raw = obj(value, '实验列表')
  exact(raw, ['items', 'diagnostics'], '实验列表')
  return {
    items: arr(raw.items, 'items').map(parseExperimentSummary),
    diagnostics: arr(raw.diagnostics, 'diagnostics').map(parseDiagnostic),
  }
}

function parseCounterexample(value: unknown): CounterexampleItem {
  const raw = obj(value, '实验反例')
  exact(raw, ['kind', 'id', 'title', 'input', 'expected', 'predicted', 'note'], '实验反例')
  return {
    kind: str(raw.kind, 'kind'),
    id: nstr(raw.id, 'id'),
    title: str(raw.title, 'title'),
    input: nstr(raw.input, 'input'),
    expected: nstr(raw.expected, 'expected'),
    predicted: nstr(raw.predicted, 'predicted'),
    note: nstr(raw.note, 'note'),
  }
}

function parseCounterexamplePage(value: unknown): CounterexamplePage {
  const raw = obj(value, '反例分页')
  exact(raw, ['items', 'total', 'limit', 'offset', 'source', 'available', 'reason'], '反例分页')
  return {
    items: arr(raw.items, 'items').map(parseCounterexample),
    total: int(raw.total, 'total', 0),
    limit: int(raw.limit, 'limit', 1),
    offset: int(raw.offset, 'offset', 0),
    source: nstr(raw.source, 'source'),
    available: bool(raw.available, 'available'),
    reason: nstr(raw.reason, 'reason'),
  }
}

export function parseExperimentDetail(value: unknown): ExperimentDetail {
  const raw = obj(value, '实验详情')
  exact(raw, [...SUMMARY_KEYS, 'counterexamples'], '实验详情')
  return {
    ...parseSummaryFields(raw),
    counterexamples: parseCounterexamplePage(raw.counterexamples),
  }
}

export type NlpModelView = {
  status: string
  execution: 'PREDICTED' | 'NOT_RUN' | 'DEGRADED'
  reason: string | null
  device: string | null
  latencyMs: number | null
  artifactVersion: string | null
  ran: boolean
  degraded: boolean
}

export type NlpSlotView = {
  op: string
  field: string
  value: unknown
  rawText: string
  start: number | null
  end: number | null
  source: string
  proposedBy: string
  objectKey: string
  target: JsonObject
  revision: number
}

export type NlpConflictView = {code: string; message: string; fields: string[]}
export type NlpEntityView = {type: string; start: number; end: number; text: string}
export type NlpStateDiffView = {
  objectKey: string
  field: string
  op: string
  previousValue: unknown
  currentValue: unknown
  changed: boolean
  source: string | null
  rawText: string
  start: number | null
  end: number | null
}

export type NlpParseView = {
  text: string
  sessionTime: string
  timezone: string
  mode: 'PREDICTED' | 'RULE_ONLY' | 'DEGRADED'
  realPrediction: boolean
  ruleDemo: boolean
  model: NlpModelView
  assistant: {
    status: string
    reason: string | null
    appliedFields: string[]
    rejectedReasons: string[]
  }
  degraded: boolean
  degradedReasons: string[]
  businessIntents: string[]
  modelIntents: string[]
  confidences: Record<string, number> | null
  thresholds: Record<string, number> | null
  entities: NlpEntityView[]
  slots: NlpSlotView[]
  missingFields: string[]
  nextQuestionFields: string[]
  clarificationFields: string[]
  conflicts: NlpConflictView[]
  applied: boolean
  stateDiff: NlpStateDiffView[]
  previousStateAvailable: boolean
  truncated: boolean
}

function stringList(value: unknown, label: string): string[] {
  return arr(value, label).map(item => str(item, label))
}

export function parseNlpParse(value: unknown): NlpParseView {
  const raw = obj(value, 'NLP 解析')
  exact(raw, [
    'text', 'session_time', 'timezone', 'mode', 'real_prediction', 'rule_demo',
    'model', 'assistant', 'degraded', 'degraded_reasons', 'business_intents',
    'model_intents', 'confidences', 'thresholds', 'entities', 'slots',
    'missing_fields', 'next_question_fields', 'clarification_fields', 'conflicts',
    'applied', 'state_diff', 'previous_state_available', 'truncated',
  ], 'NLP 解析')
  const modelRaw = obj(raw.model, '模型状态')
  exact(modelRaw, ['status', 'execution', 'reason', 'device', 'latency_ms', 'artifact_version', 'ran', 'degraded'], '模型状态')
  const assistantRaw = obj(raw.assistant, '辅助状态')
  exact(assistantRaw, ['status', 'reason', 'applied_fields', 'rejected_reasons'], '辅助状态')
  return {
    text: str(raw.text, 'text'),
    sessionTime: str(raw.session_time, 'session_time'),
    timezone: str(raw.timezone, 'timezone'),
    mode: oneOf(raw.mode, ['PREDICTED', 'RULE_ONLY', 'DEGRADED'] as const, 'mode'),
    realPrediction: bool(raw.real_prediction, 'real_prediction'),
    ruleDemo: bool(raw.rule_demo, 'rule_demo'),
    model: {
      status: str(modelRaw.status, 'model.status'),
      execution: oneOf(modelRaw.execution, ['PREDICTED', 'NOT_RUN', 'DEGRADED'] as const, 'model.execution'),
      reason: nstr(modelRaw.reason, 'model.reason'),
      device: nstr(modelRaw.device, 'model.device'),
      latencyMs: nnum(modelRaw.latency_ms, 'model.latency_ms'),
      artifactVersion: nstr(modelRaw.artifact_version, 'model.artifact_version'),
      ran: bool(modelRaw.ran, 'model.ran'),
      degraded: bool(modelRaw.degraded, 'model.degraded'),
    },
    assistant: {
      status: str(assistantRaw.status, 'assistant.status'),
      reason: nstr(assistantRaw.reason, 'assistant.reason'),
      appliedFields: stringList(assistantRaw.applied_fields, 'assistant.applied_fields'),
      rejectedReasons: stringList(assistantRaw.rejected_reasons, 'assistant.rejected_reasons'),
    },
    degraded: bool(raw.degraded, 'degraded'),
    degradedReasons: stringList(raw.degraded_reasons, 'degraded_reasons'),
    businessIntents: stringList(raw.business_intents, 'business_intents'),
    modelIntents: stringList(raw.model_intents, 'model_intents'),
    confidences: numberOrNullMap(raw.confidences, 'confidences'),
    thresholds: numberOrNullMap(raw.thresholds, 'thresholds'),
    entities: arr(raw.entities, 'entities').map(item => {
      const entry = obj(item, '实体')
      exact(entry, ['type', 'start', 'end', 'text'], '实体')
      return {
        type: str(entry.type, 'entity.type'),
        start: int(entry.start, 'entity.start', 0),
        end: int(entry.end, 'entity.end', 0),
        text: str(entry.text, 'entity.text'),
      }
    }),
    slots: arr(raw.slots, 'slots').map(item => {
      const entry = obj(item, '槽位')
      exact(entry, ['op', 'field', 'value', 'raw_text', 'start', 'end', 'source', 'proposed_by', 'object_key', 'target', 'revision'], '槽位')
      return {
        op: str(entry.op, 'slot.op'),
        field: str(entry.field, 'slot.field'),
        value: entry.value,
        rawText: str(entry.raw_text, 'slot.raw_text'),
        start: nint(entry.start, 'slot.start', 0),
        end: nint(entry.end, 'slot.end', 0),
        source: str(entry.source, 'slot.source'),
        proposedBy: str(entry.proposed_by, 'slot.proposed_by'),
        objectKey: str(entry.object_key, 'slot.object_key'),
        target: obj(entry.target, 'slot.target'),
        revision: int(entry.revision, 'slot.revision', 1),
      }
    }),
    missingFields: stringList(raw.missing_fields, 'missing_fields'),
    nextQuestionFields: stringList(raw.next_question_fields, 'next_question_fields'),
    clarificationFields: stringList(raw.clarification_fields, 'clarification_fields'),
    conflicts: arr(raw.conflicts, 'conflicts').map(item => {
      const entry = obj(item, '冲突')
      exact(entry, ['code', 'message', 'fields'], '冲突')
      return {
        code: str(entry.code, 'conflict.code'),
        message: str(entry.message, 'conflict.message'),
        fields: stringList(entry.fields, 'conflict.fields'),
      }
    }),
    applied: bool(raw.applied, 'applied'),
    stateDiff: arr(raw.state_diff, 'state_diff').map(item => {
      const entry = obj(item, '状态差异')
      exact(entry, ['object_key', 'field', 'op', 'previous_value', 'current_value', 'changed', 'source', 'raw_text', 'start', 'end'], '状态差异')
      return {
        objectKey: str(entry.object_key, 'diff.object_key'),
        field: str(entry.field, 'diff.field'),
        op: str(entry.op, 'diff.op'),
        previousValue: entry.previous_value,
        currentValue: entry.current_value,
        changed: bool(entry.changed, 'diff.changed'),
        source: nstr(entry.source, 'diff.source'),
        rawText: str(entry.raw_text, 'diff.raw_text'),
        start: nint(entry.start, 'diff.start', 0),
        end: nint(entry.end, 'diff.end', 0),
      }
    }),
    previousStateAvailable: bool(raw.previous_state_available, 'previous_state_available'),
    truncated: bool(raw.truncated, 'truncated'),
  }
}

export type TokenUsage = {
  model: string | null
  promptTokens: number | null
  completionTokens: number | null
  totalTokens: number | null
}

export type TraceTask = {
  taskId: string
  tool: string
  displayText: string
  dependsOn: string[]
  status: string
  startedAt: string | null
  finishedAt: string | null
  durationMs: number | null
  errorCode: string | null
  errorType: string | null
  blockedBy: string[]
  resultStatus: string | null
  itemCount: number | null
  degraded: boolean
  missingFields: string[]
  usage: TokenUsage | null
}

export type TraceRun = {
  runId: string
  question: string | null
  status: string
  startedAt: string | null
  finishedAt: string | null
  durationMs: number | null
  tokenUsage: TokenUsage | null
  errorCode: string | null
  tasks: TraceTask[]
}

export type ConversationTrace = {
  conversationId: string
  available: boolean
  reason: string | null
  run: TraceRun | null
}

function parseUsage(value: unknown, label: string): TokenUsage | null {
  if (value === null || value === undefined) return null
  const raw = obj(value, label)
  exact(raw, ['model', 'prompt_tokens', 'completion_tokens', 'total_tokens'], label)
  return {
    model: nstr(raw.model, `${label}.model`),
    promptTokens: nint(raw.prompt_tokens, `${label}.prompt_tokens`, 0),
    completionTokens: nint(raw.completion_tokens, `${label}.completion_tokens`, 0),
    totalTokens: nint(raw.total_tokens, `${label}.total_tokens`, 0),
  }
}

export function parseConversationTrace(value: unknown): ConversationTrace {
  const raw = obj(value, '执行追踪')
  exact(raw, ['conversation_id', 'available', 'reason', 'run'], '执行追踪')
  let run: TraceRun | null = null
  if (raw.run !== null) {
    const runRaw = obj(raw.run, '执行记录')
    exact(runRaw, ['run_id', 'question', 'status', 'started_at', 'finished_at', 'duration_ms', 'token_usage', 'error_code', 'tasks'], '执行记录')
    run = {
      runId: str(runRaw.run_id, 'run_id'),
      question: nstr(runRaw.question, 'question'),
      status: str(runRaw.status, 'status'),
      startedAt: nstr(runRaw.started_at, 'started_at'),
      finishedAt: nstr(runRaw.finished_at, 'finished_at'),
      durationMs: nnum(runRaw.duration_ms, 'duration_ms'),
      tokenUsage: parseUsage(runRaw.token_usage, 'token_usage'),
      errorCode: nstr(runRaw.error_code, 'error_code'),
      tasks: arr(runRaw.tasks, 'tasks').map(item => {
        const taskRaw = obj(item, '任务')
        exact(taskRaw, ['task_id', 'tool', 'display_text', 'depends_on', 'status', 'started_at', 'finished_at', 'duration_ms', 'error_code', 'error_type', 'blocked_by', 'result_status', 'item_count', 'degraded', 'missing_fields', 'usage'], '任务')
        return {
          taskId: str(taskRaw.task_id, 'task.task_id'),
          tool: str(taskRaw.tool, 'task.tool'),
          displayText: str(taskRaw.display_text, 'task.display_text'),
          dependsOn: stringList(taskRaw.depends_on, 'task.depends_on'),
          status: str(taskRaw.status, 'task.status'),
          startedAt: nstr(taskRaw.started_at, 'task.started_at'),
          finishedAt: nstr(taskRaw.finished_at, 'task.finished_at'),
          durationMs: nnum(taskRaw.duration_ms, 'task.duration_ms'),
          errorCode: nstr(taskRaw.error_code, 'task.error_code'),
          errorType: nstr(taskRaw.error_type, 'task.error_type'),
          blockedBy: stringList(taskRaw.blocked_by, 'task.blocked_by'),
          resultStatus: nstr(taskRaw.result_status, 'task.result_status'),
          itemCount: nint(taskRaw.item_count, 'task.item_count', 0),
          degraded: bool(taskRaw.degraded, 'task.degraded'),
          missingFields: stringList(taskRaw.missing_fields, 'task.missing_fields'),
          usage: parseUsage(taskRaw.usage, 'task.usage'),
        }
      }),
    }
  }
  return {
    conversationId: str(raw.conversation_id, 'conversation_id'),
    available: bool(raw.available, 'available'),
    reason: nstr(raw.reason, 'reason'),
    run,
  }
}
