// 正式算法实验室只读服务：实验产物、NLP 预览、执行追踪与检索分析。
import {requestApi, type FetchLike} from './conversations'
import {
  parseConversationTrace,
  parseExperimentDetail,
  parseExperimentList,
  parseNlpParse,
  type ConversationTrace,
  type ExperimentDetail,
  type ExperimentItem,
  type ExperimentDiagnostic,
  type NlpParseView,
} from './labProtocol'
import {
  parseRetrievalRead,
  parseRetrievalSearch,
  type RetrievalRead,
  type RetrievalSearch,
} from './labRetrievalProtocol'

export type {
  CounterexampleItem,
  CounterexamplePage,
  ConversationTrace,
  ExperimentDetail,
  ExperimentDiagnostic,
  ExperimentItem,
  NlpConflictView,
  NlpEntityView,
  NlpModelView,
  NlpParseView,
  NlpSlotView,
  NlpStateDiffView,
  TokenUsage,
  TraceRun,
  TraceTask,
} from './labProtocol'
export type {
  RetrievalAnalysis,
  RetrievalError,
  RetrievalEvidence,
  RetrievalHit,
  RetrievalMode,
  RetrievalRead,
  RetrievalRerankHit,
  RetrievalRrfHit,
  RetrievalSearch,
  RetrievalSufficiency,
  RetrievalTimings,
  RetrievalTrace,
} from './labRetrievalProtocol'

export async function listExperiments(fetchImpl?: FetchLike): Promise<{
  items: ExperimentItem[]
  diagnostics: ExperimentDiagnostic[]
}> {
  const data = await requestApi<unknown>('/experiments', {}, fetchImpl)
  return parseExperimentList(data)
}

export async function getExperimentDetail(
  experimentId: string,
  options: {limit?: number; offset?: number} = {},
  fetchImpl?: FetchLike,
): Promise<ExperimentDetail> {
  const params = new URLSearchParams()
  if (options.limit !== undefined) params.set('limit', String(options.limit))
  if (options.offset !== undefined) params.set('offset', String(options.offset))
  const suffix = params.toString() ? `?${params.toString()}` : ''
  const data = await requestApi<unknown>(
    `/experiments/${encodeURIComponent(experimentId)}${suffix}`,
    {},
    fetchImpl,
  )
  return parseExperimentDetail(data)
}

export async function previewNlpParse(
  text: string,
  conversationId?: string | null,
  fetchImpl?: FetchLike,
): Promise<NlpParseView> {
  const params = new URLSearchParams({text})
  if (conversationId) params.set('conversation_id', conversationId)
  const data = await requestApi<unknown>(
    `/lab/nlp/parse?${params.toString()}`,
    {},
    fetchImpl,
  )
  return parseNlpParse(data)
}

export async function getConversationTrace(
  conversationId: string,
  runId?: string | null,
  fetchImpl?: FetchLike,
): Promise<ConversationTrace> {
  const params = new URLSearchParams()
  if (runId) params.set('run_id', runId)
  const suffix = params.toString() ? `?${params.toString()}` : ''
  const data = await requestApi<unknown>(
    `/lab/conversations/${encodeURIComponent(conversationId)}/trace${suffix}`,
    {},
    fetchImpl,
  )
  return parseConversationTrace(data)
}

export async function getConversationRetrieval(
  conversationId: string,
  runId?: string | null,
  fetchImpl?: FetchLike,
): Promise<RetrievalRead> {
  const params = new URLSearchParams()
  if (runId) params.set('run_id', runId)
  const suffix = params.toString() ? `?${params.toString()}` : ''
  const data = await requestApi<unknown>(
    `/lab/conversations/${encodeURIComponent(conversationId)}/retrieval${suffix}`,
    {},
    fetchImpl,
  )
  return parseRetrievalRead(data)
}

export async function searchRetrieval(
  query: string,
  fetchImpl?: FetchLike,
): Promise<RetrievalSearch> {
  const params = new URLSearchParams({q: query})
  const data = await requestApi<unknown>(
    `/lab/retrieval/search?${params.toString()}`,
    {},
    fetchImpl,
  )
  return parseRetrievalSearch(data)
}

export function labErrorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}
