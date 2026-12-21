import {describe, expect, it} from 'vitest'
import {ApiError, type FetchLike} from './conversations'
import {
  RunEventGate,
  SseParser,
  cancelRun,
  extractRunError,
  getRun,
  isTerminalRunEvent,
  parseRunEvent,
  parseSequenceFromEventId,
  runErrorInfo,
  streamRunEvents,
  type RunEvent,
} from './runs'

function runEvent(
  sequence: number,
  type: string,
  runId = 'run-1',
  payload: Record<string, unknown> = {},
): RunEvent {
  return {
    eventId: `${runId}:${sequence}`,
    runId,
    sequence,
    type,
    timestamp: '2026-12-20T03:00:00+00:00',
    payload,
  }
}

function frameText(event: RunEvent, extra = ''): string {
  const wire = {
    event_id: event.eventId,
    run_id: event.runId,
    sequence: event.sequence,
    type: event.type,
    timestamp: event.timestamp,
    payload: event.payload,
  }
  return `id: ${event.eventId}\nevent: ${event.type}\ndata: ${JSON.stringify(wire)}\n\n${extra}`
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

function streamResponse(chunks: string[]): Response {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: {'Content-Type': 'text/event-stream'},
  })
}

function reconnectResponse(first: string): Response {
  const encoder = new TextEncoder()
  let step = 0
  const stream = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (step === 0) {
        step += 1
        controller.enqueue(encoder.encode(first))
        return
      }
      if (step === 1) {
        step += 1
        controller.error(new Error('network reset'))
      }
    },
  })
  return new Response(stream, {
    status: 200,
    headers: {'Content-Type': 'text/event-stream'},
  })
}

function recorder(handler: (url: string, init?: RequestInit) => Response) {
  const calls: Array<{url: string; init?: RequestInit}> = []
  const fetchImpl: FetchLike = async (url, init) => {
    calls.push({url, init})
    return handler(url, init)
  }
  return {calls, fetchImpl}
}

describe('SSE 解析与事件模型', () => {
  it('跨块解析 SSE，处理 CRLF、注释、多行 data 与结尾刷新', () => {
    const parser = new SseParser()
    expect(parser.push('id: run-1:1\r\nevent: message.delta\r\ndata: {"a":')).toEqual([])
    const frames = parser.push(
      '1}\r\n\r\n: keep-alive\n\ndata: line1\ndata: line2\n\ndata: tail',
    )
    expect(frames).toEqual([
      {id: 'run-1:1', event: 'message.delta', data: '{"a":1}'},
      {data: 'line1\nline2'},
    ])
    expect(parser.finish()).toEqual([{data: 'tail'}])
    expect(parser.push('data: last')).toEqual([])
    expect(parser.finish()).toEqual([{data: 'last'}])
  })

  it('转换事件 JSON 并拒绝格式错误或事件 ID 不一致的帧', () => {
    const frame = {
      id: 'run-1:2',
      event: 'message.delta',
      data: JSON.stringify({
        event_id: 'run-1:2',
        run_id: 'run-1',
        sequence: 2,
        type: 'message.delta',
        timestamp: '2026-12-20T03:00:00+00:00',
        payload: {message_id: 'm-1', text: '你好'},
      }),
    }
    expect(parseRunEvent(frame)).toEqual({
      eventId: 'run-1:2',
      runId: 'run-1',
      sequence: 2,
      type: 'message.delta',
      timestamp: '2026-12-20T03:00:00+00:00',
      payload: {message_id: 'm-1', text: '你好'},
    })
    expect(() => parseRunEvent({...frame, id: 'run-1:3'})).toThrowError(ApiError)
    expect(() => parseRunEvent({...frame, data: '{"event_id":"x"}'})).toThrowError(
      ApiError,
    )
    expect(() => parseRunEvent({...frame, data: 'not-json'})).toThrowError(ApiError)
  })

  it('按执行 ID 与序号去重，拒收旧执行、旧序号和终态后事件', () => {
    expect(isTerminalRunEvent('run.completed')).toBe(true)
    expect(isTerminalRunEvent('run.failed')).toBe(true)
    expect(isTerminalRunEvent('run.cancelled')).toBe(true)
    expect(isTerminalRunEvent('message.delta')).toBe(false)

    const gate = new RunEventGate('run-1')
    expect(gate.accept(runEvent(1, 'run.started'))).toEqual({accept: true})
    expect(gate.accept(runEvent(1, 'run.started'))).toEqual({
      accept: false,
      reason: 'duplicate',
    })
    expect(gate.accept(runEvent(2, 'message.delta', 'run-old'))).toEqual({
      accept: false,
      reason: 'other_run',
    })
    expect(gate.accept(runEvent(2, 'message.delta'))).toEqual({accept: true})
    expect(gate.lastAcceptedSequence).toBe(2)
    expect(gate.accept(runEvent(3, 'run.completed'))).toEqual({accept: true})
    expect(gate.closed).toBe(true)
    expect(gate.accept(runEvent(4, 'message.delta'))).toEqual({
      accept: false,
      reason: 'after_terminal',
    })

    const oldGate = new RunEventGate('run-1', 5)
    expect(oldGate.accept(runEvent(4, 'message.delta'))).toEqual({
      accept: false,
      reason: 'old_sequence',
    })
    expect(oldGate.accept(runEvent(6, 'message.delta'))).toEqual({accept: true})
    expect(parseSequenceFromEventId('run-1:12')).toBe(12)
    expect(parseSequenceFromEventId('run-1:12:resync')).toBe(12)
    expect(parseSequenceFromEventId('7')).toBe(7)
    expect(parseSequenceFromEventId('')).toBe(0)
  })

  it('拒绝旧画布版本、非法画布更新与旧执行画布事件', () => {
    const gate = new RunEventGate('run-1')
    expect(
      gate.accept(
        runEvent(1, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 2}),
      ),
    ).toEqual({accept: true})
    expect(
      gate.accept(
        runEvent(2, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 2}),
      ),
    ).toEqual({accept: false, reason: 'stale_canvas'})
    expect(
      gate.accept(
        runEvent(3, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 1}),
      ),
    ).toEqual({accept: false, reason: 'stale_canvas'})
    expect(
      gate.accept(
        runEvent(4, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 3}),
      ),
    ).toEqual({accept: true})
    expect(
      gate.accept(
        runEvent(5, 'canvas.updated', 'run-1', {plan_id: 'plan-2', revision: 1}),
      ),
    ).toEqual({accept: true})
    expect(
      gate.accept(
        runEvent(6, 'canvas.updated', 'run-1', {
          plan_id: 'plan-2',
          revision: 'bad',
        }),
      ),
    ).toEqual({accept: false, reason: 'invalid_canvas'})
    expect(
      gate.accept(
        runEvent(7, 'canvas.updated', 'run-old', {plan_id: 'plan-2', revision: 9}),
      ),
    ).toEqual({accept: false, reason: 'other_run'})
    expect(
      gate.accept(
        runEvent(8, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 4}),
      ),
    ).toEqual({accept: true})
  })

  it('事件流跳过旧画布更新但推进游标，不退化为重复事件', async () => {
    const events = [
      runEvent(1, 'run.started', 'run-1', {status: 'RUNNING'}),
      runEvent(2, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 2}),
      runEvent(3, 'canvas.updated', 'run-1', {plan_id: 'plan-1', revision: 1}),
      runEvent(4, 'message.delta', 'run-1', {message_id: 'm-1', text: '好'}),
      runEvent(5, 'run.completed', 'run-1', {status: 'COMPLETED'}),
    ]
    const {fetchImpl} = recorder(() => streamResponse(events.map(event => frameText(event))))
    const accepted: RunEvent[] = []
    const rejected: string[] = []
    const outcome = await streamRunEvents('run-1', {
      fetchImpl,
      onEvent: event => accepted.push(event),
      onRejected: (_event, reason) => rejected.push(reason),
    })
    expect(accepted.map(event => event.sequence)).toEqual([1, 2, 4, 5])
    expect(rejected).toEqual(['stale_canvas'])
    expect(outcome).toEqual({type: 'terminal', lastEventId: 'run-1:5'})
  })
})

describe('执行流订阅', () => {
  it('接收受控流事件、忽略重复与旧执行、终态后关闭', async () => {
    const started = runEvent(1, 'run.started', 'run-1', {status: 'RUNNING'})
    const delta = runEvent(2, 'message.delta', 'run-1', {message_id: 'm-1', text: '好'})
    const completed = runEvent(3, 'run.completed', 'run-1', {status: 'COMPLETED'})
    const {calls, fetchImpl} = recorder(() =>
      streamResponse([
        frameText(started),
        frameText(started),
        frameText(runEvent(2, 'message.delta', 'run-other')),
        frameText(delta),
        frameText(completed),
        frameText(runEvent(4, 'message.delta', 'run-1')),
      ]),
    )
    const accepted: RunEvent[] = []
    const rejected: string[] = []
    const outcome = await streamRunEvents('run-1', {
      fetchImpl,
      onEvent: event => accepted.push(event),
      onRejected: (_event, reason) => rejected.push(reason),
    })
    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe('/api/runs/run-1/events')
    expect((calls[0].init?.headers as Record<string, string>).Accept).toBe(
      'text/event-stream',
    )
    expect(accepted.map(event => event.sequence)).toEqual([1, 2, 3])
    expect(rejected).toEqual(['duplicate', 'other_run'])
    expect(outcome).toEqual({type: 'terminal', lastEventId: 'run-1:3'})
  })

  it('网络中断后携带 Last-Event-ID 重连并继续去重', async () => {
    const first = runEvent(1, 'message.delta', 'run-1', {text: '一'})
    const second = runEvent(2, 'message.delta', 'run-1', {text: '二'})
    const completed = runEvent(3, 'run.completed', 'run-1', {status: 'COMPLETED'})
    let invocation = 0
    const {calls, fetchImpl} = recorder(() => {
      invocation += 1
      if (invocation === 1) return reconnectResponse(frameText(first))
      return streamResponse([frameText(first), frameText(second), frameText(completed)])
    })
    const accepted: RunEvent[] = []
    const outcome = await streamRunEvents('run-1', {
      fetchImpl,
      sleep: async () => undefined,
      onEvent: event => accepted.push(event),
    })
    expect(calls).toHaveLength(2)
    expect((calls[0].init?.headers as Record<string, string>)['Last-Event-ID']).toBeUndefined()
    expect((calls[1].init?.headers as Record<string, string>)['Last-Event-ID']).toBe(
      'run-1:1',
    )
    expect(accepted.map(event => event.sequence)).toEqual([1, 2, 3])
    expect(outcome).toEqual({type: 'terminal', lastEventId: 'run-1:3'})
  })

  it('识别缓冲失效的 resync.required 通知并交给调用方重读快照', async () => {
    const notice = {
      event_id: 'run-1:5:resync',
      run_id: 'run-1',
      sequence: 5,
      type: 'resync.required',
      timestamp: '2026-12-20T03:00:00+00:00',
      payload: {reason: 'buffer_overflow', last_sequence: 5, status: 'RUNNING'},
    }
    const {fetchImpl} = recorder(() =>
      streamResponse([`id: run-1:5:resync\nevent: resync.required\ndata: ${JSON.stringify(notice)}\n\n`]),
    )
    const accepted: RunEvent[] = []
    const outcome = await streamRunEvents('run-1', {
      fetchImpl,
      onEvent: event => accepted.push(event),
    })
    expect(accepted).toEqual([])
    expect(outcome.type).toBe('resync')
    if (outcome.type === 'resync') {
      expect(outcome.event.type).toBe('resync.required')
      expect(outcome.event.payload).toEqual({
        reason: 'buffer_overflow',
        last_sequence: 5,
        status: 'RUNNING',
      })
      expect(outcome.lastEventId).toBe('run-1:5:resync')
    }
  })

  it('HTTP 错误体转为中文 ApiError，且不自动重试不可重试错误', async () => {
    const {calls, fetchImpl} = recorder(() =>
      jsonResponse(
        {
          error: {
            code: 'NOT_FOUND',
            message: '执行记录不存在',
            retryable: false,
            request_id: 'req-run',
          },
        },
        404,
      ),
    )
    await expect(
      streamRunEvents('missing', {fetchImpl, onEvent: () => undefined}),
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 404,
      code: 'NOT_FOUND',
      message: '执行记录不存在',
    })
    expect(calls).toHaveLength(1)
  })
})

describe('REST 服务与中文错误映射', () => {
  it('读取执行快照并转换字段，提交停止请求返回当前状态', async () => {
    const snapshot = {
      id: 'run-1',
      conversation_id: 'conv-1',
      status: 'COMPLETED',
      message_id: 'm-user',
      assistant_message_id: 'm-assistant',
      last_sequence: 6,
      started_at: '2026-12-20T03:00:00+00:00',
      finished_at: '2026-12-20T03:00:02+00:00',
      token_usage: {model: 'deepseek-flash', prompt_tokens: 3, completion_tokens: 4, total_tokens: 7},
      error_code: null,
      result: {message_id: 'm-assistant', citations: []},
    }
    const getRecorder = recorder(() => jsonResponse(snapshot))
    const run = await getRun('run-1', getRecorder.fetchImpl)
    expect(getRecorder.calls[0].url).toBe('/api/runs/run-1')
    expect(getRecorder.calls[0].init?.method ?? 'GET').toBe('GET')
    expect(run).toEqual({
      id: 'run-1',
      conversationId: 'conv-1',
      status: 'COMPLETED',
      messageId: 'm-user',
      assistantMessageId: 'm-assistant',
      lastSequence: 6,
      startedAt: '2026-12-20T03:00:00+00:00',
      finishedAt: '2026-12-20T03:00:02+00:00',
      tokenUsage: snapshot.token_usage,
      errorCode: null,
      result: {messageId: 'm-assistant', citations: []},
    })

    const cancelRecorder = recorder(() =>
      jsonResponse({id: 'run-1', status: 'CANCELLED'}),
    )
    const cancelled = await cancelRun('run-1', cancelRecorder.fetchImpl)
    expect(cancelRecorder.calls[0].url).toBe('/api/runs/run-1/cancel')
    expect(cancelRecorder.calls[0].init?.method).toBe('POST')
    expect(cancelled).toEqual({id: 'run-1', status: 'CANCELLED'})

    const invalid = recorder(() => jsonResponse({id: 'run-1'}))
    await expect(getRun('run-1', invalid.fetchImpl)).rejects.toMatchObject({
      name: 'ApiError',
      code: 'INVALID_RESPONSE',
    })
  })

  it('将错误码转为中文可诊断提示，不显示未知英文原文', () => {
    expect(runErrorInfo('DEEPSEEK_NOT_CONFIGURED')).toMatchObject({
      code: 'DEEPSEEK_NOT_CONFIGURED',
      title: '模型尚未配置',
      retryable: false,
    })
    expect(runErrorInfo('DEEPSEEK_AUTH_ERROR').message).toContain('凭据')
    expect(runErrorInfo('DEEPSEEK_TIMEOUT').message).toContain('超时')
    expect(runErrorInfo('DEEPSEEK_RATE_LIMITED').message).toContain('频繁')
    expect(runErrorInfo('DEEPSEEK_UNAVAILABLE').message).toContain('模型服务')
    expect(runErrorInfo('INTERRUPTED').title).toContain('中断')
    for (const code of [
      'DEEPSEEK_NOT_CONFIGURED',
      'DEEPSEEK_AUTH_ERROR',
      'DEEPSEEK_TIMEOUT',
      'DEEPSEEK_RATE_LIMITED',
      'DEEPSEEK_UNAVAILABLE',
      'INTERRUPTED',
    ]) {
      const info = runErrorInfo(code)
      expect(/[\u4e00-\u9fff]/.test(info.title)).toBe(true)
      expect(/[\u4e00-\u9fff]/.test(info.message)).toBe(true)
    }
    const custom = runErrorInfo('CUSTOM_CODE', '自定义中文错误说明', true)
    expect(custom).toMatchObject({
      code: 'CUSTOM_CODE',
      title: '生成失败',
      message: '自定义中文错误说明',
      retryable: true,
    })
    const raw = runErrorInfo('UNKNOWN', 'invalid api key sk-secret-value', true)
    expect(raw.message).toBe('回复生成失败，请稍后重试')
    expect(raw.message).not.toContain('sk-')

    const fromPayload = extractRunError({
      error: {code: 'DEEPSEEK_TIMEOUT', message: '模型响应超时，请稍后重试', retryable: true},
    })
    expect(fromPayload.code).toBe('DEEPSEEK_TIMEOUT')
    expect(fromPayload.retryable).toBe(true)
    expect(extractRunError({}).title).toBe('生成失败')
  })
})
