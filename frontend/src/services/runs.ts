// 正式执行流服务适配：SSE 解析、按执行与序号去重、Last-Event-ID 重连与错误映射。
import {
  ApiError,
  requestApi,
  responseError,
  type FetchLike,
} from './conversations'

export type RunEvent = {
  eventId: string
  runId: string
  sequence: number
  type: string
  timestamp: string
  payload: Record<string, unknown>
}

export type RunSnapshot = {
  id: string
  conversationId: string
  status: string
  messageId: string
  assistantMessageId: string | null
  lastSequence: number
  startedAt: string
  finishedAt: string | null
  tokenUsage: Record<string, unknown> | null
  errorCode: string | null
  result: {messageId: string; citations: unknown[]} | null
}

export type CancelRunResult = {id: string; status: string}

export type SseFrame = {id?: string; event?: string; data: string}

export type StreamOutcome =
  | {type: 'terminal'; lastEventId?: string}
  | {type: 'resync'; event: RunEvent; lastEventId?: string}
  | {type: 'closed'; lastEventId?: string}

export type StreamRunOptions = {
  fetchImpl?: FetchLike
  signal?: AbortSignal
  lastEventId?: string
  onEvent: (event: RunEvent) => void
  onRejected?: (event: RunEvent, reason: string) => void
  maxReconnects?: number
  reconnectDelayMs?: number
  sleep?: (ms: number) => Promise<void>
}

export type RunErrorInfo = {
  code: string
  title: string
  message: string
  retryable: boolean
}

const TERMINAL_TYPES = new Set(['run.completed', 'run.failed', 'run.cancelled'])

export function isTerminalRunEvent(type: string): boolean {
  return TERMINAL_TYPES.has(type)
}

function invalidResponse(message = '服务返回事件格式不正确，请稍后重试'): ApiError {
  return new ApiError(message, 0, 'INVALID_RESPONSE', true)
}

function parseJson(text: string): unknown {
  if (!text) return undefined
  try {
    return JSON.parse(text) as unknown
  } catch {
    return undefined
  }
}

function asObject(value: unknown, label = '响应', message?: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalidResponse(message ?? `服务返回${label}格式不正确，请稍后重试`)
  }
  return value as Record<string, unknown>
}

function asString(value: unknown, label: string): string {
  if (typeof value !== 'string') {
    throw invalidResponse(`服务返回字段 ${label} 格式不正确，请稍后重试`)
  }
  return value
}

function asNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null
  return asString(value, label)
}

function parseSseFrame(raw: string): SseFrame | null {
  let id: string | undefined
  let event: string | undefined
  const dataLines: string[] = []
  for (const line of raw.split(/\r?\n/)) {
    if (!line || line.startsWith(':')) continue
    const separator = line.indexOf(':')
    const field = separator === -1 ? line : line.slice(0, separator)
    let value = separator === -1 ? '' : line.slice(separator + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'id') id = value
    else if (field === 'event') event = value
    else if (field === 'data') dataLines.push(value)
  }
  if (dataLines.length === 0) return null
  const frame: SseFrame = {data: dataLines.join('\n')}
  if (id !== undefined) frame.id = id
  if (event !== undefined) frame.event = event
  return frame
}

export class SseParser {
  private buffer = ''
  private readonly delimiter = /\r?\n\r?\n/

  push(chunk: string): SseFrame[] {
    this.buffer += chunk
    const frames: SseFrame[] = []
    let match = this.delimiter.exec(this.buffer)
    while (match) {
      const raw = this.buffer.slice(0, match.index)
      this.buffer = this.buffer.slice(match.index + match[0].length)
      const frame = parseSseFrame(raw)
      if (frame) frames.push(frame)
      match = this.delimiter.exec(this.buffer)
    }
    return frames
  }

  finish(): SseFrame[] {
    if (!this.buffer.trim()) {
      this.buffer = ''
      return []
    }
    const frame = parseSseFrame(this.buffer)
    this.buffer = ''
    return frame ? [frame] : []
  }
}

export function parseRunEvent(frame: SseFrame): RunEvent {
  const raw = asObject(parseJson(frame.data), '事件')
  const eventId = asString(raw.event_id, 'event_id')
  const runId = asString(raw.run_id, 'run_id')
  const sequence = raw.sequence
  if (typeof sequence !== 'number' || !Number.isInteger(sequence) || sequence < 0) {
    throw invalidResponse('服务返回事件序号格式不正确，请稍后重试')
  }
  const type = asString(raw.type, 'type')
  const timestamp = asString(raw.timestamp, 'timestamp')
  const payload = asObject(raw.payload, 'payload')
  if (frame.id && frame.id !== eventId) {
    throw invalidResponse('服务返回事件 ID 与数据不一致，请稍后重试')
  }
  return {eventId, runId, sequence, type, timestamp, payload}
}

export function parseSequenceFromEventId(eventId?: string): number {
  if (!eventId) return 0
  const parts = eventId.trim().split(':')
  for (let index = parts.length - 1; index >= 0; index -= 1) {
    if (/^\d+$/.test(parts[index])) return Number(parts[index])
  }
  return 0
}

export type GateDecision = {
  accept: boolean
  reason?: 'other_run' | 'old_sequence' | 'duplicate' | 'after_terminal'
}

export class RunEventGate {
  private lastSequence: number
  private terminal = false

  constructor(
    readonly runId: string,
    lastSequence = 0,
  ) {
    this.lastSequence = lastSequence
  }

  get lastAcceptedSequence(): number {
    return this.lastSequence
  }

  get closed(): boolean {
    return this.terminal
  }

  accept(event: RunEvent): GateDecision {
    if (event.runId !== this.runId) return {accept: false, reason: 'other_run'}
    if (this.terminal) return {accept: false, reason: 'after_terminal'}
    if (event.sequence <= this.lastSequence) {
      return {
        accept: false,
        reason: event.sequence === this.lastSequence ? 'duplicate' : 'old_sequence',
      }
    }
    this.lastSequence = event.sequence
    if (isTerminalRunEvent(event.type)) this.terminal = true
    return {accept: true}
  }
}

function isAbortError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) return true
  return (
    typeof error === 'object' &&
    error !== null &&
    'name' in error &&
    (error as {name?: string}).name === 'AbortError'
  )
}

export async function streamRunEvents(
  runId: string,
  options: StreamRunOptions,
): Promise<StreamOutcome> {
  const fetchImpl: FetchLike =
    options.fetchImpl ?? ((input, init) => fetch(input, init))
  const maxReconnects = options.maxReconnects ?? 3
  const reconnectDelayMs = options.reconnectDelayMs ?? 300
  const sleep =
    options.sleep ??
    ((ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms)))
  const gate = new RunEventGate(runId, parseSequenceFromEventId(options.lastEventId))
  let lastEventId = options.lastEventId
  let reconnects = 0

  const handleFrames = (frames: SseFrame[]): StreamOutcome | null => {
    for (const frame of frames) {
      const event = parseRunEvent(frame)
      if (event.type === 'resync.required') {
        return {type: 'resync', event, lastEventId: event.eventId}
      }
      const decision = gate.accept(event)
      if (!decision.accept) {
        options.onRejected?.(event, decision.reason ?? 'rejected')
        continue
      }
      lastEventId = event.eventId
      reconnects = 0
      options.onEvent(event)
      if (isTerminalRunEvent(event.type)) {
        return {type: 'terminal', lastEventId: event.eventId}
      }
    }
    return null
  }

  const retryOrFail = async (message: string, code: string): Promise<boolean> => {
    if (reconnects < maxReconnects) {
      reconnects += 1
      await sleep(reconnectDelayMs)
      return true
    }
    throw new ApiError(message, 0, code, true)
  }

  while (true) {
    if (options.signal?.aborted) return {type: 'closed', lastEventId}
    let response: Response
    try {
      const headers: Record<string, string> = {Accept: 'text/event-stream'}
      if (lastEventId) headers['Last-Event-ID'] = lastEventId
      response = await fetchImpl(`/api/runs/${encodeURIComponent(runId)}/events`, {
        method: 'GET',
        headers,
        signal: options.signal,
      })
    } catch (error) {
      if (isAbortError(error, options.signal)) return {type: 'closed', lastEventId}
      if (
        await retryOrFail(
          '无法连接本地服务，请确认 RailMind 服务已启动',
          'NETWORK_ERROR',
        )
      ) {
        continue
      }
      return {type: 'closed', lastEventId}
    }
    if (!response.ok) {
      const data = parseJson(await response.text())
      const apiError = responseError(response, data)
      if (apiError.retryable) {
        if (await retryOrFail(apiError.message, apiError.code)) continue
      }
      throw apiError
    }

    let outcome: StreamOutcome | null = null
    try {
      if (!response.body) {
        const parser = new SseParser()
        const text = await response.text()
        outcome = handleFrames([...parser.push(text), ...parser.finish()])
      } else {
        const reader = response.body.getReader()
        const decoder = new TextDecoder()
        const parser = new SseParser()
        try {
          while (!outcome) {
            const {done, value} = await reader.read()
            if (done) {
              const frames = [
                ...parser.push(decoder.decode()),
                ...parser.finish(),
              ]
              outcome = handleFrames(frames)
              break
            }
            const frames = parser.push(decoder.decode(value, {stream: true}))
            outcome = handleFrames(frames)
          }
        } finally {
          await reader.cancel().catch(() => undefined)
        }
      }
    } catch (error) {
      if (error instanceof ApiError) throw error
      if (isAbortError(error, options.signal)) return {type: 'closed', lastEventId}
      if (
        await retryOrFail('回复连接中断，请稍后重试', 'STREAM_ERROR')
      ) {
        continue
      }
      return {type: 'closed', lastEventId}
    }
    if (outcome) return outcome
    if (reconnects < maxReconnects) {
      reconnects += 1
      await sleep(reconnectDelayMs)
      continue
    }
    return {type: 'closed', lastEventId}
  }
}

export function toRunSnapshot(value: unknown): RunSnapshot {
  const raw = asObject(value)
  const lastSequence = raw.last_sequence
  if (
    typeof lastSequence !== 'number' ||
    !Number.isInteger(lastSequence) ||
    lastSequence < 0
  ) {
    throw invalidResponse('服务返回字段 last_sequence 格式不正确，请稍后重试')
  }
  const tokenUsage =
    raw.token_usage === null || raw.token_usage === undefined
      ? null
      : asObject(raw.token_usage, 'token_usage')
  let result: RunSnapshot['result'] = null
  if (raw.result !== null && raw.result !== undefined) {
    const rawResult = asObject(raw.result, 'result')
    if (!Array.isArray(rawResult.citations)) {
      throw invalidResponse('服务返回字段 result.citations 格式不正确，请稍后重试')
    }
    result = {
      messageId: asString(rawResult.message_id, 'result.message_id'),
      citations: rawResult.citations,
    }
  }
  return {
    id: asString(raw.id, 'id'),
    conversationId: asString(raw.conversation_id, 'conversation_id'),
    status: asString(raw.status, 'status'),
    messageId: asString(raw.message_id, 'message_id'),
    assistantMessageId: asNullableString(
      raw.assistant_message_id,
      'assistant_message_id',
    ),
    lastSequence,
    startedAt: asString(raw.started_at, 'started_at'),
    finishedAt: asNullableString(raw.finished_at, 'finished_at'),
    tokenUsage,
    errorCode: asNullableString(raw.error_code, 'error_code'),
    result,
  }
}

export async function getRun(
  runId: string,
  fetchImpl?: FetchLike,
): Promise<RunSnapshot> {
  const data = await requestApi<unknown>(
    `/runs/${encodeURIComponent(runId)}`,
    {},
    fetchImpl,
  )
  return toRunSnapshot(data)
}

export async function cancelRun(
  runId: string,
  fetchImpl?: FetchLike,
): Promise<CancelRunResult> {
  const data = await requestApi<unknown>(
    `/runs/${encodeURIComponent(runId)}/cancel`,
    {method: 'POST'},
    fetchImpl,
  )
  const raw = asObject(data)
  return {
    id: asString(raw.id, 'id'),
    status: asString(raw.status, 'status'),
  }
}

const RUN_ERRORS: Record<
  string,
  {title: string; message: string; retryable: boolean}
> = {
  DEEPSEEK_NOT_CONFIGURED: {
    title: '模型尚未配置',
    message: '尚未配置 DeepSeek 凭据，请检查后端配置后重试',
    retryable: false,
  },
  DEEPSEEK_AUTH_ERROR: {
    title: '模型凭据异常',
    message: 'DeepSeek 凭据无效或权限不足，请检查配置',
    retryable: false,
  },
  DEEPSEEK_TIMEOUT: {
    title: '模型响应超时',
    message: '模型响应超时，已保留已生成内容，请稍后重试',
    retryable: true,
  },
  DEEPSEEK_RATE_LIMITED: {
    title: '模型请求频繁',
    message: '模型请求过于频繁，请稍后重试',
    retryable: true,
  },
  DEEPSEEK_UNAVAILABLE: {
    title: '模型服务不可用',
    message: '暂时无法连接模型服务，请稍后重试',
    retryable: true,
  },
  INTERRUPTED: {
    title: '执行已中断',
    message: '上次执行因服务中断而结束，请重新发送消息',
    retryable: true,
  },
  NETWORK_ERROR: {
    title: '无法连接服务',
    message: '无法连接本地服务，请确认 RailMind 服务已启动',
    retryable: true,
  },
  STREAM_ERROR: {
    title: '连接中断',
    message: '回复连接中断，请稍后重试',
    retryable: true,
  },
}

function hasChinese(value: string): boolean {
  return /[\u4e00-\u9fff]/.test(value)
}

export function runErrorInfo(
  code?: string | null,
  message?: string | null,
  retryable?: boolean,
): RunErrorInfo {
  const key = typeof code === 'string' && code ? code : 'UNKNOWN'
  const known = RUN_ERRORS[key]
  const ifaceMessage =
    known?.message ??
    (typeof message === 'string' && hasChinese(message)
      ? message
      : '回复生成失败，请稍后重试')
  return {
    code: key,
    title: known?.title ?? '生成失败',
    message: ifaceMessage,
    retryable: retryable ?? known?.retryable ?? true,
  }
}

export function extractRunError(payload: Record<string, unknown>): RunErrorInfo {
  const raw =
    typeof payload.error === 'object' && payload.error !== null
      ? (payload.error as Record<string, unknown>)
      : {}
  return runErrorInfo(
    typeof raw.code === 'string' ? raw.code : null,
    typeof raw.message === 'string' ? raw.message : null,
    typeof raw.retryable === 'boolean' ? raw.retryable : true,
  )
}
