// 算法实验室视图模型：实验分组行、状态标签、耗时/Token 与区间标注计算。
import type {
  ExperimentDiagnostic,
  ExperimentItem,
  NlpEntityView,
  NlpSlotView,
  TokenUsage,
} from '../services/lab'

type JsonObject = Record<string, unknown>

export const EXPERIMENT_GROUPS = [
  {
    title: '意图与槽位',
    headers: ['实验组', '意图 Macro F1', '集合准确率', '实体 F1', '延迟', '样本数'],
    rows: [
      {code: 'E0', experimentId: 'nlp-e0', name: '字符 TF-IDF + LR'},
      {code: 'E1', experimentId: 'nlp-e1', name: 'MacBERT · 当前句'},
      {code: 'E2', experimentId: 'nlp-e2', name: 'MacBERT · 上轮回复'},
      {code: 'E3', experimentId: 'nlp-e3', name: 'MacBERT · 状态摘要'},
    ],
  },
  {
    title: '知识检索',
    headers: ['实验组', 'Recall@5', 'MRR@5', '条款全命中', 'P95', '样本数'],
    rows: [
      {code: 'R0', experimentId: 'rag-r0-r3', name: 'BM25'},
      {code: 'R1', experimentId: 'rag-r0-r3', name: 'BGE 向量'},
      {code: 'R2', experimentId: 'rag-r0-r3', name: 'RRF 融合'},
      {code: 'R3', experimentId: 'rag-r0-r3', name: 'BGE 重排'},
    ],
  },
  {
    title: '行程搜索',
    headers: ['实验组', '可行率', '总价', '总耗时', '搜索耗时', '搜索节点'],
    rows: [
      {code: 'P0', experimentId: 'planning-p0', name: '完整枚举'},
      {code: 'P1', experimentId: 'planning-p1', name: '逐段贪心'},
      {code: 'P2', experimentId: 'planning-p2', name: '约束剪枝 DFS'},
    ],
  },
] as const

export type ExperimentRow = {
  code: string
  name: string
  experimentId: string
  found: boolean
  cells: string[]
  diagnostic: string
}

function asObject(value: unknown): JsonObject | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as JsonObject
    : null
}

function asNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

export function formatMetric(value: unknown): string {
  const number = asNumber(value)
  if (number === null) return '—'
  if (Number.isInteger(number)) return String(number)
  return String(Number(number.toFixed(4)))
}

function ratioText(value: unknown): string {
  const object = asObject(value)
  if (object) {
    const numerator = asNumber(object.numerator)
    const denominator = asNumber(object.denominator)
    if (numerator !== null && denominator !== null) return `${numerator}/${denominator}`
  }
  return formatMetric(value)
}

export function formatDuration(value: number | null): string {
  if (value === null) return '未知'
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`
  return `${Number(value.toFixed(1))} ms`
}

export function usageText(usage: TokenUsage | null): string {
  if (!usage) return 'Token 未记录（未知）'
  const value = (item: number | null) => item === null ? '未知' : String(item)
  const model = usage.model ?? '模型未知'
  return `${model} · 输入 ${value(usage.promptTokens)} · 输出 ${value(usage.completionTokens)} · 合计 ${value(usage.totalTokens)}`
}

export function taskStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    COMPLETED: '已完成', FAILED: '失败', CANCELLED: '已取消', SKIPPED: '已跳过',
    RUNNING: '运行中', PENDING: '等待中',
  }
  return labels[status] ?? status
}

export function nlpModeLabel(mode: string): string {
  if (mode === 'PREDICTED') return '真实模型预测'
  if (mode === 'RULE_ONLY') return '规则演示（本地模型未运行）'
  if (mode === 'DEGRADED') return '降级（本地模型失败，规则兜底）'
  return '未解析'
}

export function retrievalModeLabel(mode: string): string {
  const labels: Record<string, string> = {
    REAL: '真实检索（BGE 重排）',
    DEGRADED: '降级检索',
    DEGRADED_RRF_FALLBACK: '降级（重排失败，回退 RRF）',
    NO_EVIDENCE: '无依据（未生成引用）',
    NEEDS_CLARIFICATION: '需澄清（适用条件冲突或不足）',
    UNAVAILABLE: '检索不可用',
    FAILED: '检索失败',
  }
  return labels[mode] ?? mode
}

function nlpCells(item: ExperimentItem): string[] {
  const metrics = item.metrics
  const latency = asObject(metrics.latency)
  const p95 = latency ? asNumber(latency.p95_ms) : null
  const sample = asNumber(metrics.sample_count) ?? item.sampleCount
  return [
    formatMetric(metrics.intent_macro_f1),
    formatMetric(metrics.intent_exact_match_rate),
    formatMetric(metrics.entity_strict_micro_f1),
    p95 === null ? '—' : `${formatMetric(p95)} ms`,
    sample === null ? '—' : String(sample),
  ]
}

function ragCells(item: ExperimentItem, code: string): string[] {
  const metrics = item.metrics
  const splits = asObject(metrics.splits)
  const all = splits ? asObject(splits.all) : null
  const retrieval = all ? asObject(all.retrieval) : null
  const group = retrieval ? asObject(retrieval[code]) : null
  const latencyMap = asObject(metrics.latency_ms)
  const latency = latencyMap ? asObject(latencyMap[code]) : null
  const p95 = latency ? asNumber(latency.p95_ms) : null
  const sample = asNumber(metrics.question_count) ?? item.sampleCount
  return [
    group ? ratioText(group.recall_at_5) : '—',
    group ? ratioText(group.mrr_at_5) : '—',
    group ? ratioText(group.required_full_hit) : '—',
    p95 === null ? '—' : `${formatMetric(p95)} ms`,
    sample === null ? '—' : String(sample),
  ]
}

function planningCells(item: ExperimentItem): string[] {
  const metrics = item.metrics
  const sample = asNumber(metrics.scenario_count) ?? item.sampleCount
  return [
    formatMetric(metrics.feasible_match_rate ?? metrics.p0_feasible_match_rate),
    formatMetric(metrics.average_total_price_fen ?? metrics.avg_total_price_fen),
    formatMetric(metrics.average_total_minutes ?? metrics.avg_total_minutes),
    formatMetric(metrics.average_elapsed_ms ?? metrics.elapsed_ms),
    formatMetric(metrics.total_visited_nodes ?? metrics.visited_nodes) === '—'
      ? (sample === null ? '—' : String(sample))
      : formatMetric(metrics.total_visited_nodes ?? metrics.visited_nodes),
  ]
}

export function buildExperimentRows(
  groupIndex: number,
  items: ExperimentItem[],
  diagnostics: ExperimentDiagnostic[],
): ExperimentRow[] {
  const group = EXPERIMENT_GROUPS[groupIndex] ?? EXPERIMENT_GROUPS[0]
  const byId = new Map(items.map(item => [item.experimentId, item]))
  return group.rows.map(row => {
    const item = byId.get(row.experimentId)
    if (!item) {
      const diagnostic = diagnostics.find(entry =>
        entry.experimentId === row.experimentId
        || (entry.code === 'ROOT_MISSING' && entry.experimentId === null))
      return {
        code: row.code,
        name: row.name,
        experimentId: row.experimentId,
        found: false,
        cells: ['未找到实验产物', '—', '—', '—', '—'],
        diagnostic: diagnostic?.message ?? '未找到对应实验产物（缺少 experiment_run.json）',
      }
    }
    let cells: string[]
    if (groupIndex === 0) cells = nlpCells(item)
    else if (groupIndex === 1) cells = ragCells(item, row.code)
    else cells = planningCells(item)
    return {
      code: row.code,
      name: row.name,
      experimentId: row.experimentId,
      found: true,
      cells,
      diagnostic: '',
    }
  })
}

export type AnnotationMark = {start: number; end: number; color: number}

export function buildAnnotationMarks(
  text: string,
  entities: NlpEntityView[],
  slots: NlpSlotView[],
  realPrediction: boolean,
): AnnotationMark[] {
  const length = [...text].length
  const ranges: AnnotationMark[] = []
  if (realPrediction) {
    entities.forEach((entity, index) => {
      if (entity.start >= 0 && entity.end > entity.start && entity.end <= length) {
        ranges.push({start: entity.start, end: entity.end, color: index % 3})
      }
    })
    return ranges
  }
  slots.forEach((slot, index) => {
    if (slot.start !== null && slot.end !== null && slot.end > slot.start && slot.end <= length) {
      ranges.push({start: slot.start, end: slot.end, color: index % 3})
    }
  })
  return ranges
}

export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return '无'
  if (typeof value === 'string') return value
  try {
    const text = JSON.stringify(value)
    return text.length > 160 ? `${text.slice(0, 159)}…` : text
  } catch {
    return String(value)
  }
}
