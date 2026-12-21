// 正式入口的会话 REST 服务适配：集中处理字段转换、错误与日期分组。
export type Conversation = {
  id: string
  title: string | null
  createdAt: string
  updatedAt: string
}

export type ConversationMessage = {
  id: string
  role: string
  content: string
  citations: unknown[]
  status: string
  feedback: string | null
  createdAt: string
}

export type MessageSubmission = {
  messageId: string
  runId: string
  status: string
}

export type ConversationGroup = '今天' | '昨天' | '过去七天'
export const USER_MESSAGE_ROLE = 'user'

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>

export type MessageSource = 'text' | 'voice'

type JsonObject = Record<string, unknown>

const STATUS_MESSAGES: Record<number, string> = {
  404: '会话不存在或已被删除',
  409: '请求与当前状态冲突，请刷新后重试',
  422: '请求参数不合法',
  500: '服务内部错误，请稍后重试',
  503: '本地服务暂不可用，请稍后重试',
}

export class ApiError extends Error {
  status: number
  code: string
  retryable: boolean
  requestId: string
  latestRevision?: number
  latestTripId?: string

  constructor(
    message: string,
    status = 0,
    code = 'HTTP_ERROR',
    retryable = false,
    requestId = '',
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.retryable = retryable
    this.requestId = requestId
  }
}

export function isFormalRuntime(
  locationLike: Pick<Location, 'protocol'> | undefined = typeof location === 'undefined'
    ? undefined
    : location,
): boolean {
  return locationLike?.protocol === 'http:' || locationLike?.protocol === 'https:'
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

export function toConversation(value: unknown): Conversation {
  const raw = asObject(value)
  return {
    id: asString(raw.id, 'id'),
    title: asNullableString(raw.title, 'title'),
    createdAt: asString(raw.created_at, 'created_at'),
    updatedAt: asString(raw.updated_at, 'updated_at'),
  }
}

export function toConversationMessage(value: unknown): ConversationMessage {
  const raw = asObject(value)
  if (!Array.isArray(raw.citations)) {
    throw new ApiError('服务返回字段 citations 格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return {
    id: asString(raw.id, 'id'),
    role: asString(raw.role, 'role'),
    content: asString(raw.content, 'content'),
    citations: raw.citations,
    status: asString(raw.status, 'status'),
    feedback: asNullableString(raw.feedback, 'feedback'),
    createdAt: asString(raw.created_at, 'created_at'),
  }
}

export function toMessageSubmission(value: unknown): MessageSubmission {
  const raw = asObject(value)
  return {
    messageId: asString(raw.message_id, 'message_id'),
    runId: asString(raw.run_id, 'run_id'),
    status: asString(raw.status, 'status'),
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

export function responseError(response: Response, data: unknown): ApiError {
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
      const apiError = new ApiError(message, response.status, code, retryable, requestId)
      if (
        typeof raw.latest_revision === 'number' &&
        Number.isInteger(raw.latest_revision) &&
        raw.latest_revision >= 1
      ) {
        apiError.latestRevision = raw.latest_revision
      }
      if (typeof raw.latest_trip_id === 'string' && raw.latest_trip_id) {
        apiError.latestTripId = raw.latest_trip_id
      }
      return apiError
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

export async function requestApi<T>(
  path: string,
  options: {method?: string; body?: unknown} = {},
  fetchImpl?: FetchLike,
): Promise<T> {
  const fetcher: FetchLike = fetchImpl ?? ((input, init) => fetch(input, init))
  const method = options.method ?? 'GET'
  const init: RequestInit = {method}
  if (options.body !== undefined) {
    init.headers = {'Content-Type': 'application/json'}
    init.body = JSON.stringify(options.body)
  }
  let response: Response
  try {
    response = await fetcher(`/api${path}`, init)
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error
    throw new ApiError('无法连接本地服务，请确认 RailMind 服务已启动', 0, 'NETWORK_ERROR', true)
  }
  if (response.status === 204) return undefined as T
  const data = parseJson(await response.text())
  if (!response.ok) throw responseError(response, data)
  return data as T
}

export async function listConversations(
  q = '',
  fetchImpl?: FetchLike,
): Promise<Conversation[]> {
  const query = q ? `?q=${encodeURIComponent(q)}` : ''
  const data = await requestApi<unknown>(`/conversations${query}`, {}, fetchImpl)
  const raw = asObject(data)
  if (!Array.isArray(raw.items)) {
    throw new ApiError('服务返回会话列表格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return raw.items.map(toConversation)
}

export async function createConversation(
  title?: string,
  fetchImpl?: FetchLike,
): Promise<Conversation> {
  const body = title === undefined ? {} : {title}
  const data = await requestApi<unknown>(
    '/conversations',
    {method: 'POST', body},
    fetchImpl,
  )
  return toConversation(data)
}

export async function createConversationForTrip(
  tripId: string,
  title?: string,
  fetchImpl?: FetchLike,
): Promise<Conversation> {
  const body: Record<string, unknown> = {trip_id: tripId}
  if (title !== undefined) body.title = title
  const data = await requestApi<unknown>(
    '/conversations',
    {method: 'POST', body},
    fetchImpl,
  )
  return toConversation(data)
}

export async function getConversation(
  id: string,
  fetchImpl?: FetchLike,
): Promise<Conversation> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}`,
    {},
    fetchImpl,
  )
  return toConversation(data)
}

export async function renameConversation(
  id: string,
  title: string,
  fetchImpl?: FetchLike,
): Promise<Conversation> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}`,
    {method: 'PATCH', body: {title}},
    fetchImpl,
  )
  return toConversation(data)
}

export async function deleteConversation(id: string, fetchImpl?: FetchLike): Promise<void> {
  await requestApi<void>(`/conversations/${encodeURIComponent(id)}`, {method: 'DELETE'}, fetchImpl)
}

export async function getConversationMessages(
  id: string,
  fetchImpl?: FetchLike,
): Promise<ConversationMessage[]> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/messages`,
    {},
    fetchImpl,
  )
  const raw = asObject(data)
  if (!Array.isArray(raw.items)) {
    throw new ApiError('服务返回消息列表格式不正确', 0, 'INVALID_RESPONSE', true)
  }
  return raw.items.map(toConversationMessage)
}

export async function postConversationMessage(
  id: string,
  input: {
    clientMessageId: string
    content: string
    source: MessageSource
    canvas?: Record<string, unknown> | null
    writeGuard?: boolean
  },
  fetchImpl?: FetchLike,
): Promise<MessageSubmission> {
  const body: Record<string, unknown> = {
    client_message_id: input.clientMessageId,
    content: input.content,
    source: input.source,
  }
  if (input.canvas !== undefined) body.canvas = input.canvas
  if (input.writeGuard) body.write_guard = true
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(id)}/messages`,
    {method: 'POST', body},
    fetchImpl,
  )
  return toMessageSubmission(data)
}

const shanghaiDate = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

function shanghaiDay(value: Date): number | null {
  if (Number.isNaN(value.getTime())) return null
  const parts = shanghaiDate.formatToParts(value)
  const part = (type: Intl.DateTimeFormatPartTypes) =>
    Number(parts.find(item => item.type === type)?.value)
  const year = part('year')
  const month = part('month')
  const day = part('day')
  if (!year || !month || !day) return null
  return Math.floor(Date.UTC(year, month - 1, day) / 86_400_000)
}

export function conversationGroup(
  updatedAt: string,
  now: Date = new Date(),
): ConversationGroup | null {
  const updated = new Date(updatedAt)
  const updatedDay = shanghaiDay(updated)
  const today = shanghaiDay(now)
  if (updatedDay === null || today === null) return null
  const difference = today - updatedDay
  if (difference <= 0) return '今天'
  if (difference === 1) return '昨天'
  // 过去七天严格指 2～7 个日历日前；更早或无法判断日期的会话不进入默认分组侧栏，
  // 仍可由后端搜索 q 返回并在搜索弹窗中打开。
  if (difference <= 7) return '过去七天'
  return null
}

export function newClientMessageId(): string {
  if (typeof globalThis.crypto?.randomUUID === 'function') {
    return globalThis.crypto.randomUUID()
  }
  return `msg-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`
}
