// 知识问答可信引用：解析后端经校验的引用对象，损坏项不生成可点击链接。
import {ApiError} from './conversations'

export type KnowledgeCitation = {
  index: number
  evidenceId: string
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
  available: boolean
  unavailableReason: string | null
  readerUrl: string
}

type JsonObject = Record<string, unknown>

function invalid(message: string): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}

function asObject(value: unknown): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid('服务返回引用对象格式不正确')
  }
  return value as JsonObject
}

function asString(value: unknown, label: string): string {
  if (typeof value !== 'string') {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}

function asNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return asString(value, label)
}

function asBoolean(value: unknown, label: string): boolean {
  if (typeof value !== 'boolean') {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}

function asPositiveInteger(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) {
    throw invalid(`服务返回字段 ${label} 格式不正确`)
  }
  return value
}

export function toCitation(value: unknown): KnowledgeCitation {
  const raw = asObject(value)
  return {
    index: asPositiveInteger(raw.index, 'index'),
    evidenceId: asString(raw.evidence_id, 'evidence_id'),
    chunkId: asString(raw.chunk_id, 'chunk_id'),
    documentId: asString(raw.document_id, 'document_id'),
    version: asString(raw.version, 'version'),
    title: asString(raw.title, 'title'),
    publisher: asString(raw.publisher, 'publisher'),
    category: asString(raw.category, 'category'),
    sourceUrl: asString(raw.source_url, 'source_url'),
    section: asString(raw.section, 'section'),
    location: asString(raw.location, 'location'),
    excerpt: asString(raw.excerpt, 'excerpt'),
    verifiedAt: asNullableString(raw.verified_at, 'verified_at'),
    available: asBoolean(raw.available, 'available'),
    unavailableReason: asNullableString(
      raw.unavailable_reason,
      'unavailable_reason',
    ),
    readerUrl: asString(raw.reader_url, 'reader_url'),
  }
}

export function parseCitationsSafe(value: unknown): KnowledgeCitation[] {
  if (!Array.isArray(value)) return []
  const result: KnowledgeCitation[] = []
  for (const item of value) {
    try {
      result.push(toCitation(item))
    } catch {
      // 损坏或缺失字段的引用不生成链接，保持安全降级。
    }
  }
  return result
}
