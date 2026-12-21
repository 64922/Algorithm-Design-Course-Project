// 回答版本与分支视图服务适配：只承载视图恢复、版本元数据与反馈持久化。
import type {Turn} from './demo'
import {parseCitationsSafe, type KnowledgeCitation} from './citations'
import {
  ApiError,
  requestApi,
  toConversationMessage,
  type ConversationMessage,
  type FetchLike,
  type MessageSource,
  type MessageSubmission,
} from './conversations'

export type BranchTurnView = {
  turnId: string
  versionId: string
  versionPosition: number
  versionCount: number
  userMessageId: string
  assistantMessageId: string | null
  runId: string | null
  question: string
  answer: string
  assistantStatus: string | null
  runStatus: string | null
  errorCode: string | null
  citations: KnowledgeCitation[]
  feedback: string | null
  canvas: Record<string, unknown> | null
}

export type BranchView = {items: BranchTurnView[]}

export type VersionSubmission = MessageSubmission & {
  turnId: string
  versionPosition: number
  versionCount: number
}

export type VersionAction = 'EDIT' | 'REGENERATE' | 'RETRY'

type JsonObject = Record<string, unknown>

function invalid(message: string): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}

function asObject(value: unknown, label = '数据'): JsonObject {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid(`服务返回${label}格式不正确，请稍后重试`)
  }
  return value as JsonObject
}

function asString(value: unknown, label: string): string {
  if (typeof value !== 'string') {
    throw invalid(`服务返回字段 ${label} 格式不正确，请稍后重试`)
  }
  return value
}

function asNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return asString(value, label)
}

function asInteger(value: unknown, label: string): number {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) {
    throw invalid(`服务返回字段 ${label} 格式不正确，请稍后重试`)
  }
  return value
}

function toBranchItem(value: unknown): BranchTurnView {
  const raw = asObject(value, '分支视图')
  if (!Array.isArray(raw.citations)) {
    throw invalid('服务返回字段 citations 格式不正确，请稍后重试')
  }
  let canvas: Record<string, unknown> | null = null
  if (raw.canvas !== null && raw.canvas !== undefined) {
    canvas = asObject(raw.canvas, 'canvas')
  }
  return {
    turnId: asString(raw.turn_id, 'turn_id'),
    versionId: asString(raw.version_id, 'version_id'),
    versionPosition: asInteger(raw.version_position, 'version_position'),
    versionCount: asInteger(raw.version_count, 'version_count'),
    userMessageId: asString(raw.user_message_id, 'user_message_id'),
    assistantMessageId: asNullableString(
      raw.assistant_message_id,
      'assistant_message_id',
    ),
    runId: asNullableString(raw.run_id, 'run_id'),
    question: asString(raw.question, 'question'),
    answer: asString(raw.answer, 'answer'),
    assistantStatus: asNullableString(raw.assistant_status, 'assistant_status'),
    runStatus: asNullableString(raw.run_status, 'run_status'),
    errorCode: asNullableString(raw.error_code, 'error_code'),
    citations: parseCitationsSafe(raw.citations),
    feedback: asNullableString(raw.feedback, 'feedback'),
    canvas,
  }
}

function toBranchView(value: unknown): BranchView {
  const raw = asObject(value, '分支视图')
  if (!Array.isArray(raw.items)) {
    throw invalid('服务返回分支视图列表格式不正确，请稍后重试')
  }
  return {items: raw.items.map(toBranchItem)}
}

export async function getConversationBranches(
  id: string,
  fetchImpl?: FetchLike,
): Promise<BranchView> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/branches`,
    {},
    fetchImpl,
  )
  return toBranchView(data)
}

export async function selectConversationBranch(
  id: string,
  input: {
    turnId: string
    versionPosition: number
    canvas?: Record<string, unknown> | null
  },
  fetchImpl?: FetchLike,
): Promise<BranchView> {
  const body: Record<string, unknown> = {
    turn_id: input.turnId,
    version_position: input.versionPosition,
  }
  if (input.canvas !== undefined) body.canvas = input.canvas
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/branches/select`,
    {method: 'POST', body},
    fetchImpl,
  )
  return toBranchView(data)
}

export async function submitConversationVersion(
  id: string,
  messageId: string,
  input: {
    clientMessageId: string
    action: VersionAction
    content?: string
    source: MessageSource
    canvas?: Record<string, unknown> | null
  },
  fetchImpl?: FetchLike,
): Promise<VersionSubmission> {
  const body: Record<string, unknown> = {
    client_message_id: input.clientMessageId,
    action: input.action,
    source: input.source,
  }
  if (input.content !== undefined) body.content = input.content
  if (input.canvas !== undefined) body.canvas = input.canvas
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/messages/${encodeURIComponent(messageId)}/versions`,
    {method: 'POST', body},
    fetchImpl,
  )
  const raw = asObject(data)
  return {
    messageId: asString(raw.message_id, 'message_id'),
    runId: asString(raw.run_id, 'run_id'),
    status: asString(raw.status, 'status'),
    turnId: asString(raw.turn_id, 'turn_id'),
    versionPosition: asInteger(raw.version_position, 'version_position'),
    versionCount: asInteger(raw.version_count, 'version_count'),
  }
}

export async function updateConversationFeedback(
  id: string,
  messageId: string,
  value: 'UP' | 'DOWN' | null,
  fetchImpl?: FetchLike,
): Promise<ConversationMessage> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/messages/${encodeURIComponent(messageId)}/feedback`,
    {method: 'PATCH', body: {value}},
    fetchImpl,
  )
  return toConversationMessage(data)
}

export function canvasFromTurns(list: Turn[]) {
  for (let index = list.length - 1; index >= 0; index -= 1) {
    if (list[index].canvas) return list[index].canvas
  }
  return undefined
}

export function canvasFromView(view: BranchView) {
  for (let index = view.items.length - 1; index >= 0; index -= 1) {
    if (view.items[index].canvas) return view.items[index].canvas
  }
  return undefined
}

export function normalizeCanvasSnapshot(raw: unknown): {
  trip?: unknown
  route?: unknown
  id?: number
  num?: number
  mode?: number
} | null {
  if (!raw || typeof raw !== 'object') return null
  const value = raw as Record<string, unknown>
  const result: {
    trip?: unknown
    route?: unknown
    id?: number
    num?: number
    mode?: number
  } = {}
  if ('trip' in value) result.trip = value.trip
  if ('route' in value) result.route = value.route
  if (typeof value.id === 'number') result.id = value.id
  if (typeof value.num === 'number') result.num = value.num
  if (typeof value.mode === 'number') result.mode = value.mode
  return result
}

export function restoreTurnsFromBranchView(view: BranchView): Turn[] {
  const turns: Turn[] = []
  for (const item of view.items) {
    const turn: Turn = {
      q: item.question,
      a: item.answer,
      steps: [],
      pendingReply: !item.assistantMessageId,
      turnId: item.turnId,
      userMessageId: item.userMessageId,
      runId: item.runId ?? undefined,
      assistantMessageId: item.assistantMessageId ?? undefined,
    }
    if (item.assistantMessageId) {
      if (item.assistantStatus === 'CANCELLED') turn.stopped = true
      if (item.assistantStatus === 'FAILED') {
        turn.error = {
          title: '上次回复未完成',
          message: '上次生成因超时或服务异常中断，可重试。',
        }
      }
    }
    if (item.feedback === 'UP') turn.vote = 1
    else if (item.feedback === 'DOWN') turn.vote = -1
    if (item.canvas) {
      turn.canvas = item.canvas as unknown as NonNullable<Turn['canvas']>
    }
    if (item.citations.length) {
      turn.citations = item.citations
    }
    if (item.versionCount > 1) {
      turn.versions = Array.from({length: item.versionCount}, () => undefined)
      turn.position = item.versionPosition
    }
    turns.push(turn)
  }
  return turns
}
