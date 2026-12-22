// 检索分析只读协议解析：严格字段校验、camelCase 转换。
import {arr, bool, int, invalid, keys as checkKeys, nint, nstr, num, obj, oneOf, str} from './canvasJson'
import type {JsonObject} from './canvasJson'

function exact(raw: JsonObject, allowed: readonly string[], label: string): void {
  checkKeys(raw, allowed, label)
  for (const key of allowed) {
    if (!(key in raw)) throw invalid(`服务返回${label}缺少字段 ${key}`)
  }
}

function stringList(value: unknown, label: string): string[] {
  return arr(value, label).map(item => str(item, label))
}

function nnum(value: unknown, label: string): number | null {
  if (value === null || value === undefined) return null
  return num(value, label)
}

export type RetrievalHit = {rank: number; chunkId: string; score: number}
export type RetrievalRrfHit = {
  rank: number; chunkId: string; rrfScore: number
  bm25Rank: number | null; vectorRank: number | null
}
export type RetrievalRerankHit = {rank: number; chunkId: string; score: number; rrfRank: number}
export type RetrievalTrace = {
  bm25: RetrievalHit[]
  vector: RetrievalHit[]
  rrf: RetrievalRrfHit[]
  rerank: RetrievalRerankHit[] | null
  reranked: boolean
  finalChunkIds: string[]
}
export type RetrievalTimings = {
  lexicalMs: number; vectorMs: number; fusionMs: number
  rerankMs: number; expansionMs: number; totalMs: number
}
export type RetrievalEvidence = {
  chunkId: string
  documentId: string
  version: string
  title: string
  publisher: string
  category: string
  sourceUrl: string
  section: string
  location: string
  excerpt: string
  verifiedAt: string | null
  verificationStatus: string
  rank: number
  rankSource: string
  rrfRank: number | null
  bm25Rank: number | null
  vectorRank: number | null
  rerankScore: number | null
  expandedFrom: string | null
  expansionReason: string | null
  elapsedMs: number
}
export type RetrievalSufficiency = {
  level: string
  sufficient: boolean
  requiresClarification: boolean
  missingFields: string[]
  reasons: string[]
  conflicts: {chunkIds: string[]; reason: string}[]
  officialLookupUrl: string
}
export type RetrievalError = {code: string; message: string; retryable: boolean}
export type RetrievalMode =
  | 'REAL' | 'DEGRADED' | 'DEGRADED_RRF_FALLBACK' | 'NO_EVIDENCE'
  | 'NEEDS_CLARIFICATION' | 'UNAVAILABLE' | 'FAILED'
export type RetrievalAnalysis = {
  status: string
  mode: RetrievalMode
  degraded: boolean
  degradedReasons: string[]
  reranked: boolean
  originalQuery: string
  resolvedQuery: string
  conditions: Record<string, string>
  category: string | null
  indexGeneration: string | null
  embeddingModel: string | null
  queriedAt: string | null
  timingsMs: RetrievalTimings | null
  sufficiency: RetrievalSufficiency | null
  trace: RetrievalTrace | null
  evidence: RetrievalEvidence[]
  error: RetrievalError | null
  runId: string | null
}
export type RetrievalRead = {
  conversationId: string
  runId: string | null
  available: boolean
  reason: string | null
  analysis: RetrievalAnalysis | null
}
export type RetrievalSearch = {query: string; analysis: RetrievalAnalysis}

function parseRetrievalAnalysis(value: unknown): RetrievalAnalysis {
  const raw = obj(value, '检索分析')
  exact(raw, ['status', 'mode', 'degraded', 'degraded_reasons', 'reranked', 'original_query', 'resolved_query', 'conditions', 'category', 'index_generation', 'embedding_model', 'queried_at', 'timings_ms', 'sufficiency', 'trace', 'evidence', 'error', 'run_id'], '检索分析')
  const conditions: Record<string, string> = {}
  for (const [key, item] of Object.entries(obj(raw.conditions, 'conditions'))) {
    conditions[key] = str(item, `conditions.${key}`)
  }
  let timings: RetrievalTimings | null = null
  if (raw.timings_ms !== null) {
    const t = obj(raw.timings_ms, '耗时')
    exact(t, ['lexical_ms', 'vector_ms', 'fusion_ms', 'rerank_ms', 'expansion_ms', 'total_ms'], '耗时')
    timings = {
      lexicalMs: num(t.lexical_ms, 'lexical_ms', 0),
      vectorMs: num(t.vector_ms, 'vector_ms', 0),
      fusionMs: num(t.fusion_ms, 'fusion_ms', 0),
      rerankMs: num(t.rerank_ms, 'rerank_ms', 0),
      expansionMs: num(t.expansion_ms, 'expansion_ms', 0),
      totalMs: num(t.total_ms, 'total_ms', 0),
    }
  }
  let sufficiency: RetrievalSufficiency | null = null
  if (raw.sufficiency !== null) {
    const s = obj(raw.sufficiency, '充分性')
    exact(s, ['level', 'sufficient', 'requires_clarification', 'missing_fields', 'reasons', 'conflicts', 'official_lookup_url'], '充分性')
    sufficiency = {
      level: str(s.level, 'sufficiency.level'),
      sufficient: bool(s.sufficient, 'sufficiency.sufficient'),
      requiresClarification: bool(s.requires_clarification, 'sufficiency.requires_clarification'),
      missingFields: stringList(s.missing_fields, 'missing_fields'),
      reasons: stringList(s.reasons, 'reasons'),
      conflicts: arr(s.conflicts, 'conflicts').map(item => {
        const c = obj(item, '冲突')
        exact(c, ['chunk_ids', 'reason'], '冲突')
        return {chunkIds: stringList(c.chunk_ids, 'chunk_ids'), reason: str(c.reason, 'reason')}
      }),
      officialLookupUrl: str(s.official_lookup_url, 'official_lookup_url'),
    }
  }
  let trace: RetrievalTrace | null = null
  if (raw.trace !== null) {
    const t = obj(raw.trace, '检索轨迹')
    exact(t, ['bm25', 'vector', 'rrf', 'rerank', 'reranked', 'final_chunk_ids'], '检索轨迹')
    const hit = (item: unknown) => {
      const h = obj(item, '命中')
      exact(h, ['rank', 'chunk_id', 'score'], '命中')
      return {rank: int(h.rank, 'rank', 1), chunkId: str(h.chunk_id, 'chunk_id'), score: num(h.score, 'score')}
    }
    trace = {
      bm25: arr(t.bm25, 'bm25').map(hit),
      vector: arr(t.vector, 'vector').map(hit),
      rrf: arr(t.rrf, 'rrf').map(item => {
        const h = obj(item, 'RRF 命中')
        exact(h, ['rank', 'chunk_id', 'rrf_score', 'bm25_rank', 'vector_rank'], 'RRF 命中')
        return {
          rank: int(h.rank, 'rank', 1),
          chunkId: str(h.chunk_id, 'chunk_id'),
          rrfScore: num(h.rrf_score, 'rrf_score'),
          bm25Rank: nint(h.bm25_rank, 'bm25_rank', 1),
          vectorRank: nint(h.vector_rank, 'vector_rank', 1),
        }
      }),
      rerank: t.rerank === null ? null : arr(t.rerank, 'rerank').map(item => {
        const h = obj(item, '重排命中')
        exact(h, ['rank', 'chunk_id', 'score', 'rrf_rank'], '重排命中')
        return {
          rank: int(h.rank, 'rank', 1),
          chunkId: str(h.chunk_id, 'chunk_id'),
          score: num(h.score, 'score'),
          rrfRank: int(h.rrf_rank, 'rrf_rank', 1),
        }
      }),
      reranked: bool(t.reranked, 'reranked'),
      finalChunkIds: stringList(t.final_chunk_ids, 'final_chunk_ids'),
    }
  }
  let error: RetrievalError | null = null
  if (raw.error !== null) {
    const e = obj(raw.error, '检索错误')
    exact(e, ['code', 'message', 'retryable'], '检索错误')
    error = {
      code: str(e.code, 'error.code'),
      message: str(e.message, 'error.message'),
      retryable: bool(e.retryable, 'error.retryable'),
    }
  }
  return {
    status: str(raw.status, 'status'),
    mode: oneOf(raw.mode, ['REAL', 'DEGRADED', 'DEGRADED_RRF_FALLBACK', 'NO_EVIDENCE', 'NEEDS_CLARIFICATION', 'UNAVAILABLE', 'FAILED'] as const, 'mode'),
    degraded: bool(raw.degraded, 'degraded'),
    degradedReasons: stringList(raw.degraded_reasons, 'degraded_reasons'),
    reranked: bool(raw.reranked, 'reranked'),
    originalQuery: str(raw.original_query, 'original_query'),
    resolvedQuery: str(raw.resolved_query, 'resolved_query'),
    conditions,
    category: nstr(raw.category, 'category'),
    indexGeneration: nstr(raw.index_generation, 'index_generation'),
    embeddingModel: nstr(raw.embedding_model, 'embedding_model'),
    queriedAt: nstr(raw.queried_at, 'queried_at'),
    timingsMs: timings,
    sufficiency,
    trace,
    evidence: arr(raw.evidence, 'evidence').map(item => {
      const ev = obj(item, '证据')
      exact(ev, ['chunk_id', 'document_id', 'version', 'title', 'publisher', 'category', 'source_url', 'section', 'location', 'excerpt', 'verified_at', 'verification_status', 'rank', 'rank_source', 'rrf_rank', 'bm25_rank', 'vector_rank', 'rerank_score', 'expanded_from', 'expansion_reason', 'elapsed_ms'], '证据')
      return {
        chunkId: str(ev.chunk_id, 'chunk_id'),
        documentId: str(ev.document_id, 'document_id'),
        version: str(ev.version, 'version'),
        title: str(ev.title, 'title'),
        publisher: str(ev.publisher, 'publisher'),
        category: str(ev.category, 'category'),
        sourceUrl: str(ev.source_url, 'source_url'),
        section: str(ev.section, 'section'),
        location: str(ev.location, 'location'),
        excerpt: str(ev.excerpt, 'excerpt'),
        verifiedAt: nstr(ev.verified_at, 'verified_at'),
        verificationStatus: str(ev.verification_status, 'verification_status'),
        rank: int(ev.rank, 'rank', 1),
        rankSource: str(ev.rank_source, 'rank_source'),
        rrfRank: nint(ev.rrf_rank, 'rrf_rank', 1),
        bm25Rank: nint(ev.bm25_rank, 'bm25_rank', 1),
        vectorRank: nint(ev.vector_rank, 'vector_rank', 1),
        rerankScore: nnum(ev.rerank_score, 'rerank_score'),
        expandedFrom: nstr(ev.expanded_from, 'expanded_from'),
        expansionReason: nstr(ev.expansion_reason, 'expansion_reason'),
        elapsedMs: num(ev.elapsed_ms, 'elapsed_ms', 0),
      }
    }),
    error,
    runId: nstr(raw.run_id, 'run_id'),
  }
}

export function parseRetrievalRead(value: unknown): RetrievalRead {
  const raw = obj(value, '检索分析读取')
  exact(raw, ['conversation_id', 'run_id', 'available', 'reason', 'analysis'], '检索分析读取')
  return {
    conversationId: str(raw.conversation_id, 'conversation_id'),
    runId: nstr(raw.run_id, 'run_id'),
    available: bool(raw.available, 'available'),
    reason: nstr(raw.reason, 'reason'),
    analysis: raw.analysis === null ? null : parseRetrievalAnalysis(raw.analysis),
  }
}

export function parseRetrievalSearch(value: unknown): RetrievalSearch {
  const raw = obj(value, '检索诊断')
  exact(raw, ['query', 'analysis'], '检索诊断')
  return {
    query: str(raw.query, 'query'),
    analysis: parseRetrievalAnalysis(raw.analysis),
  }
}
