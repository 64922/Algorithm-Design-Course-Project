// 正式入口的铁路知识 REST 服务适配：集中转换 snake_case 字段与错误。
import {ApiError, type FetchLike} from './conversations'
import {toCitation, type KnowledgeCitation} from './citations'

export type KnowledgeCategory = {
  name: string
  documentCount: number
  availableCount: number
}

export type KnowledgeListItem = {
  id: string
  title: string
  publisher: string
  category: string
  scope: string
  version: string
  sourceUrl: string
  effectiveAt: string | null
  expiresAt: string | null
  verifiedAt: string | null
  keywords: string[]
  available: boolean
  unavailableReason: string | null
}

export type KnowledgeChunk = {
  id: string
  parentId: string | null
  section: string
  position: number
  location: string
  content: string
  relatedIds: string[]
}

export type KnowledgeVersion = {
  id: string
  version: string
  enabled: boolean
  available: boolean
  verifiedAt: string | null
  effectiveAt: string | null
  expiresAt: string | null
  unavailableReason: string | null
}

export type KnowledgeDetail = KnowledgeListItem & {
  chunks: KnowledgeChunk[]
  versions: KnowledgeVersion[]
}

export type KnowledgeList = {
  items: KnowledgeListItem[]
  categories: KnowledgeCategory[]
  total: number
}

export type KnowledgeAskStatus =
  | 'ANSWERED'
  | 'NEEDS_CLARIFICATION'
  | 'CONFLICT'
  | 'NO_EVIDENCE'
  | 'UNAVAILABLE'
  | 'BLOCKED'
  | 'FAILED'

export type KnowledgeResolution = {
  originalQuery: string
  resolvedQuery: string
  topic: string | null
  topicLabel: string | null
  subtopic: string | null
  conditions: Record<string, string>
  subjectTerms: string[]
  negation: string[]
  timeTerms: string[]
  followedFrom: string | null
  carriedContext: string[]
  topicChanged: boolean
  clearedContext: string[]
  isFollowup: boolean
  isKnowledge: boolean
  explanation: string[]
}

export type KnowledgeValidation = {
  citationExistence: {
    checked: boolean
    valid: boolean
    referencedIds: string[]
    invalidIds: string[]
    providedIds: string[]
  }
  conclusionSupport: {
    checked: boolean
    supported: boolean
    violations: Array<{code: string; detail: string}>
    numbersChecked: string[]
  }
  blockedReasons: string[]
}

export type KnowledgeSufficiency = {
  level: string
  sufficient: boolean
  requiresClarification: boolean
  missingFields: string[]
  reasons: string[]
  conflicts: Array<{chunkIds: string[]; reason: string}>
  officialLookupUrl: string
}

export type KnowledgeAskResult = {
  answer: string
  citations: KnowledgeCitation[]
  status: KnowledgeAskStatus
  reasonCode: string | null
  officialLookupUrl: string
  resolution: KnowledgeResolution
  validation: KnowledgeValidation
  sufficiency: KnowledgeSufficiency | null
  missingFields: string[]
}

export type KnowledgeHistoryTurn = {
  role: 'user' | 'assistant'
  content: string
}

const ASK_STATUSES: ReadonlySet<string> = new Set([
  'ANSWERED',
  'NEEDS_CLARIFICATION',
  'CONFLICT',
  'NO_EVIDENCE',
  'UNAVAILABLE',
  'BLOCKED',
  'FAILED',
])

type JsonObject = Record<string, unknown>

const STATUS_MESSAGES: Record<number, string> = {
  404: '知识文档不存在',
  422: '请求参数不合法',
  500: '服务内部错误，请稍后重试',
  503: '本地服务暂不可用，请稍后重试',
}

function asObject(value: unknown): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ApiError('服务返回数据格式不正确，请稍后重试', 0, 'INVALID_RESPONSE', true)
  }
  return value as JsonObject
}

function asString(value: unknown, label: string): string {
  if (typeof value !== 'string') {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

function asNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return asString(value, label)
}

function asBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

function asNumber(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value
}

function asStringArray(value: unknown, label: string): string[] {
  if (!Array.isArray(value) || value.some(item => typeof item !== 'string')) {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value as string[]
}

export function toKnowledgeCategory(value: unknown): KnowledgeCategory {
  const raw = asObject(value)
  return {
    name: asString(raw.name, 'name'),
    documentCount: asNumber(raw.document_count, 'document_count'),
    availableCount: asNumber(raw.available_count, 'available_count'),
  }
}

export function toKnowledgeListItem(value: unknown): KnowledgeListItem {
  const raw = asObject(value)
  return {
    id: asString(raw.id, 'id'),
    title: asString(raw.title, 'title'),
    publisher: asString(raw.publisher, 'publisher'),
    category: asString(raw.category, 'category'),
    scope: asString(raw.scope, 'scope'),
    version: asString(raw.version, 'version'),
    sourceUrl: asString(raw.source_url, 'source_url'),
    effectiveAt: asNullableString(raw.effective_at, 'effective_at'),
    expiresAt: asNullableString(raw.expires_at, 'expires_at'),
    verifiedAt: asNullableString(raw.verified_at, 'verified_at'),
    keywords: asStringArray(raw.keywords, 'keywords'),
    available: asBoolean(raw.available, 'available'),
    unavailableReason: asNullableString(raw.unavailable_reason, 'unavailable_reason'),
  }
}

export function toKnowledgeChunk(value: unknown): KnowledgeChunk {
  const raw = asObject(value)
  return {
    id: asString(raw.id, 'id'),
    parentId: asNullableString(raw.parent_id, 'parent_id'),
    section: asString(raw.section, 'section'),
    position: asNumber(raw.position, 'position'),
    location: asString(raw.location, 'location'),
    content: asString(raw.content, 'content'),
    relatedIds: asStringArray(raw.related_ids, 'related_ids'),
  }
}

export function toKnowledgeVersion(value: unknown): KnowledgeVersion {
  const raw = asObject(value)
  return {
    id: asString(raw.id, 'id'),
    version: asString(raw.version, 'version'),
    enabled: asBoolean(raw.enabled, 'enabled'),
    available: asBoolean(raw.available, 'available'),
    verifiedAt: asNullableString(raw.verified_at, 'verified_at'),
    effectiveAt: asNullableString(raw.effective_at, 'effective_at'),
    expiresAt: asNullableString(raw.expires_at, 'expires_at'),
    unavailableReason: asNullableString(raw.unavailable_reason, 'unavailable_reason'),
  }
}

export function toKnowledgeList(value: unknown): KnowledgeList {
  const raw = asObject(value)
  if (!Array.isArray(raw.items) || !Array.isArray(raw.categories)) {
    throw new ApiError('服务返回知识列表格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return {
    items: raw.items.map(toKnowledgeListItem),
    categories: raw.categories.map(toKnowledgeCategory),
    total: asNumber(raw.total, 'total'),
  }
}

export function toKnowledgeDetail(value: unknown): KnowledgeDetail {
  const raw = asObject(value)
  if (!Array.isArray(raw.chunks) || !Array.isArray(raw.versions)) {
    throw new ApiError('服务返回知识详情格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return {
    ...toKnowledgeListItem(raw),
    chunks: raw.chunks.map(toKnowledgeChunk),
    versions: raw.versions.map(toKnowledgeVersion),
  }
}

function asStringRecord(value: unknown, label: string): Record<string, string> {
  const raw = asObject(value)
  const result: Record<string, string> = {}
  for (const [key, item] of Object.entries(raw)) {
    result[key] = asString(item, `${label}.${key}`)
  }
  return result
}

function asStringArrayValue(value: unknown, label: string): string[] {
  if (!Array.isArray(value)) {
    throw new ApiError(`服务返回字段 ${label} 格式不正确`, 0, 'INVALID_RESPONSE', true)
  }
  return value.map((item, index) => asString(item, `${label}[${index}]`))
}

function asBooleanValue(value: unknown, label: string): boolean {
  return asBoolean(value, label)
}

export function toKnowledgeResolution(value: unknown): KnowledgeResolution {
  const raw = asObject(value)
  const topic = asNullableString(raw.topic, 'topic')
  const topicLabel = asNullableString(raw.topic_label, 'topic_label')
  const subtopic = asNullableString(raw.subtopic, 'subtopic')
  const followedFrom = asNullableString(raw.followed_from, 'followed_from')
  return {
    originalQuery: asString(raw.original_query, 'original_query'),
    resolvedQuery: asString(raw.resolved_query, 'resolved_query'),
    topic,
    topicLabel,
    subtopic,
    conditions: asStringRecord(raw.conditions, 'conditions'),
    subjectTerms: asStringArrayValue(raw.subject_terms, 'subject_terms'),
    negation: asStringArrayValue(raw.negation, 'negation'),
    timeTerms: asStringArrayValue(raw.time_terms, 'time_terms'),
    followedFrom,
    carriedContext: asStringArrayValue(raw.carried_context, 'carried_context'),
    topicChanged: asBooleanValue(raw.topic_changed, 'topic_changed'),
    clearedContext: asStringArrayValue(raw.cleared_context, 'cleared_context'),
    isFollowup: asBooleanValue(raw.is_followup, 'is_followup'),
    isKnowledge: asBooleanValue(raw.is_knowledge, 'is_knowledge'),
    explanation: asStringArrayValue(raw.explanation, 'explanation'),
  }
}

export function toKnowledgeValidation(value: unknown): KnowledgeValidation {
  const raw = asObject(value)
  const existenceRaw = asObject(raw.citation_existence)
  const supportRaw = asObject(raw.conclusion_support)
  if (!Array.isArray(supportRaw.violations)) {
    throw new ApiError('服务返回字段 conclusion_support.violations 格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  const violations = supportRaw.violations.map(item => {
    const rawViolation = asObject(item)
    return {
      code: asString(rawViolation.code, 'violations.code'),
      detail: asString(rawViolation.detail, 'violations.detail'),
    }
  })
  return {
    citationExistence: {
      checked: asBooleanValue(existenceRaw.checked, 'citation_existence.checked'),
      valid: asBooleanValue(existenceRaw.valid, 'citation_existence.valid'),
      referencedIds: asStringArrayValue(existenceRaw.referenced_ids, 'citation_existence.referenced_ids'),
      invalidIds: asStringArrayValue(existenceRaw.invalid_ids, 'citation_existence.invalid_ids'),
      providedIds: asStringArrayValue(existenceRaw.provided_ids, 'citation_existence.provided_ids'),
    },
    conclusionSupport: {
      checked: asBooleanValue(supportRaw.checked, 'conclusion_support.checked'),
      supported: asBooleanValue(supportRaw.supported, 'conclusion_support.supported'),
      violations,
      numbersChecked: asStringArrayValue(supportRaw.numbers_checked, 'conclusion_support.numbers_checked'),
    },
    blockedReasons: asStringArrayValue(raw.blocked_reasons, 'blocked_reasons'),
  }
}

export function toKnowledgeSufficiency(value: unknown): KnowledgeSufficiency | null {
  if (value === null || value === undefined) return null
  const raw = asObject(value)
  if (!Array.isArray(raw.conflicts)) {
    throw new ApiError('服务返回字段 sufficiency.conflicts 格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  const conflicts = raw.conflicts.map(item => {
    const rawConflict = asObject(item)
    return {
      chunkIds: asStringArrayValue(rawConflict.chunk_ids, 'conflicts.chunk_ids'),
      reason: asString(rawConflict.reason, 'conflicts.reason'),
    }
  })
  return {
    level: asString(raw.level, 'sufficiency.level'),
    sufficient: asBooleanValue(raw.sufficient, 'sufficiency.sufficient'),
    requiresClarification: asBooleanValue(
      raw.requires_clarification,
      'sufficiency.requires_clarification',
    ),
    missingFields: asStringArrayValue(raw.missing_fields, 'sufficiency.missing_fields'),
    reasons: asStringArrayValue(raw.reasons, 'sufficiency.reasons'),
    conflicts,
    officialLookupUrl: asString(raw.official_lookup_url, 'sufficiency.official_lookup_url'),
  }
}

export function toKnowledgeAskResult(value: unknown): KnowledgeAskResult {
  const raw = asObject(value)
  if (!Array.isArray(raw.citations)) {
    throw new ApiError('服务返回字段 citations 格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  const status = asString(raw.status, 'status')
  if (!ASK_STATUSES.has(status)) {
    throw new ApiError('服务返回字段 status 格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return {
    answer: asString(raw.answer, 'answer'),
    citations: raw.citations.map(toCitation),
    status: status as KnowledgeAskStatus,
    reasonCode: asNullableString(raw.reason_code, 'reason_code'),
    officialLookupUrl: asString(raw.official_lookup_url, 'official_lookup_url'),
    resolution: toKnowledgeResolution(raw.resolution),
    validation: toKnowledgeValidation(raw.validation),
    sufficiency: toKnowledgeSufficiency(raw.sufficiency),
    missingFields: asStringArrayValue(raw.missing_fields, 'missing_fields'),
  }
}

function parseJson(text: string): unknown {
  if (!text) return undefined
  try {
    return JSON.parse(text) as unknown
  } catch {
    return undefined
  }
}

function responseError(response: Response, data: unknown): ApiError {
  if (typeof data === 'object' && data !== null && 'error' in data) {
    const error = (data as {error?: unknown}).error
    if (typeof error === 'object' && error !== null) {
      const raw = error as JsonObject
      const code = typeof raw.code === 'string' ? raw.code : 'HTTP_ERROR'
      const message =
        typeof raw.message === 'string' && raw.message
          ? raw.message
          : STATUS_MESSAGES[response.status] || '请求处理失败'
      const retryable = typeof raw.retryable === 'boolean' ? raw.retryable : false
      const requestId =
        typeof raw.request_id === 'string'
          ? raw.request_id
          : response.headers.get('X-Request-ID') || ''
      return new ApiError(message, response.status, code, retryable, requestId)
    }
  }
  return new ApiError(
    STATUS_MESSAGES[response.status] || `请求失败（${response.status}）`,
    response.status,
    'HTTP_ERROR',
    response.status >= 500,
    response.headers.get('X-Request-ID') || '',
  )
}

async function request(path: string, fetchImpl?: FetchLike): Promise<unknown> {
  const fetcher: FetchLike = fetchImpl ?? ((input, init) => fetch(input, init))
  let response: Response
  try {
    response = await fetcher(`/api${path}`, {method: 'GET'})
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError('无法连接本地服务，请确认 RailMind 服务已启动', 0, 'NETWORK_ERROR', true)
  }
  const data = parseJson(await response.text())
  if (!response.ok) throw responseError(response, data)
  return data
}

export async function listKnowledge(
  params: {category?: string; q?: string} = {},
  fetchImpl?: FetchLike,
): Promise<KnowledgeList> {
  const search: string[] = []
  if (params.category) search.push(`category=${encodeURIComponent(params.category)}`)
  const term = params.q?.trim()
  if (term) search.push(`q=${encodeURIComponent(term)}`)
  const query = search.length ? `?${search.join('&')}` : ''
  const data = await request(`/knowledge${query}`, fetchImpl)
  return toKnowledgeList(data)
}

export async function getKnowledge(
  id: string,
  version?: string,
  fetchImpl?: FetchLike,
): Promise<KnowledgeDetail> {
  const query = version ? `?version=${encodeURIComponent(version)}` : ''
  const data = await request(`/knowledge/${encodeURIComponent(id)}${query}`, fetchImpl)
  return toKnowledgeDetail(data)
}

export async function askKnowledge(
  input: {question: string; history?: KnowledgeHistoryTurn[]},
  fetchImpl?: FetchLike,
): Promise<KnowledgeAskResult> {
  const fetcher: FetchLike = fetchImpl ?? ((url, init) => fetch(url, init))
  const body: Record<string, unknown> = {question: input.question}
  if (input.history !== undefined) body.history = input.history
  let response: Response
  try {
    response = await fetcher('/api/knowledge/ask', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError('无法连接本地服务，请确认 RailMind 服务已启动', 0, 'NETWORK_ERROR', true)
  }
  const data = parseJson(await response.text())
  if (!response.ok) throw responseError(response, data)
  return toKnowledgeAskResult(data)
}
