import {describe, expect, it} from 'vitest'
import type {ConversationMessage, FetchLike} from './conversations'
import type {Turn} from './demo'
import {
  createActiveRun,
  finalizeRunTurn,
  followFormalRun,
  handleRunEvent,
  requestCancel,
  type ActiveRun,
  type FormalRunDeps,
} from './formalRun'
import type {RunEvent} from './runs'

function runEvent(
  sequence: number,
  type: string,
  payload: Record<string, unknown> = {},
): RunEvent {
  return {
    eventId: `run-1:${sequence}`,
    runId: 'run-1',
    sequence,
    type,
    timestamp: '2026-12-20T03:00:00+00:00',
    payload,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

function sseResponse(events: RunEvent[]): Response {
  const encoder = new TextEncoder()
  const payload = events
    .map(event => {
      const wire = {
        event_id: event.eventId,
        run_id: event.runId,
        sequence: event.sequence,
        type: event.type,
        timestamp: event.timestamp,
        payload: event.payload,
      }
      return (
        `id: ${event.eventId}\nevent: ${event.type}\n` +
        `data: ${JSON.stringify(wire)}\n\n`
      )
    })
    .join('')
  return new Response(encoder.encode(payload), {
    status: 200,
    headers: {'Content-Type': 'text/event-stream'},
  })
}

function snapshot(
  status: string,
  assistantMessageId: string | null = 'assistant-1',
): Record<string, unknown> {
  return {
    id: 'run-1',
    conversation_id: 'conv-1',
    status,
    message_id: 'user-1',
    assistant_message_id: assistantMessageId,
    last_sequence: 5,
    started_at: '2026-12-20T03:00:00+00:00',
    finished_at: '2026-12-20T03:00:02+00:00',
    token_usage: null,
    error_code: status === 'FAILED' ? 'DEEPSEEK_UNAVAILABLE' : null,
    result: assistantMessageId
      ? {message_id: assistantMessageId, citations: []}
      : null,
  }
}

function persisted(content: string, status = 'CANCELLED'): ConversationMessage {
  return {
    id: 'assistant-1',
    role: 'assistant',
    content,
    citations: [],
    status,
    feedback: null,
    createdAt: '2026-12-20T03:00:01+00:00',
  }
}

function harness(initial: Turn[], fetchImpl?: FetchLike) {
  const state = {
    current: null as ActiveRun | null,
    turns: initial,
    step: -1,
    ended: 0,
    notices: [] as string[],
    persisted: [] as ConversationMessage[],
    messageLoads: 0,
  }
  const deps: FormalRunDeps = {
    getCurrent: () => state.current,
    setCurrent: run => {
      state.current = run
    },
    setTurns: update => {
      state.turns = update(state.turns)
    },
    setStep: value => {
      state.step = value
    },
    endRun: () => {
      state.ended += 1
    },
    submitMessage: async () => ({
      messageId: 'user-1',
      runId: 'run-1',
      status: 'PENDING',
    }),
    loadMessages: async () => {
      state.messageLoads += 1
      return state.persisted
    },
    notify: message => state.notices.push(message),
    activeKey: () => 1,
    fetchImpl,
  }
  return {state, deps}
}

describe('正式执行收尾与停止对账', () => {
  it('仅 completed 将进度记为全部完成，cancelled/failed 保留未完成状态', () => {
    const {state, deps} = harness([])
    const cancelledRun = createActiveRun(1, 0)
    state.current = cancelledRun
    state.turns = [{q: '问一', a: '部分回答', steps: ['生成回复', '补充']}]
    finalizeRunTurn(cancelledRun, 'cancelled', deps)
    expect(state.turns[0]).toMatchObject({
      a: '部分回答',
      stopped: true,
      pendingReply: false,
      finished: 0,
    })
    expect(state.turns[0].error).toBeUndefined()

    const failedRun = createActiveRun(1, 0)
    state.current = failedRun
    state.turns = [{q: '问二', a: '部分回答', steps: ['生成回复', '补充']}]
    finalizeRunTurn(failedRun, 'failed', deps, {
      title: '模型服务不可用',
      message: '暂时无法连接模型服务，请稍后重试',
    })
    expect(state.turns[0]).toMatchObject({
      pendingReply: false,
      finished: 0,
      error: {title: '模型服务不可用', message: '暂时无法连接模型服务，请稍后重试'},
    })
    expect(state.turns[0].stopped).toBeUndefined()

    const completedRun = createActiveRun(1, 0)
    state.current = completedRun
    state.turns = [{q: '问三', a: '完整回答', steps: ['生成回复', '补充']}]
    finalizeRunTurn(completedRun, 'completed', deps)
    expect(state.turns[0]).toMatchObject({
      pendingReply: false,
      finished: 2,
    })
    expect(state.turns[0].stopped).toBeUndefined()
    expect(state.turns[0].error).toBeUndefined()
    expect(state.ended).toBe(3)
    expect(state.current).toBeNull()
  })

  it('停止请求在途时仍接收已生成增量并记录助手消息 ID', () => {
    const {state, deps} = harness([{q: '问', a: '已显示', steps: ['生成回复']}])
    const run = createActiveRun(1, 0)
    run.stopping = true
    state.current = run
    handleRunEvent(
      run,
      runEvent(2, 'message.delta', {message_id: 'assistant-1', text: '尾段'}),
      deps,
    )
    expect(run.text).toBe('尾段')
    expect(run.assistantMessageId).toBe('assistant-1')
    expect(state.turns[0].a).toBe('已显示尾段')
    expect(state.turns[0].pendingReply).toBe(false)
  })

  it('停止返回 CANCELLED 时先取快照对账落库正文再收尾', async () => {
    const calls: Array<{url: string; method: string}> = []
    const fetchImpl: FetchLike = async (url, init) => {
      calls.push({url, method: init?.method ?? 'GET'})
      if (url === '/api/runs/run-1/cancel') {
        return jsonResponse({id: 'run-1', status: 'CANCELLED'})
      }
      if (url === '/api/runs/run-1') {
        return jsonResponse(snapshot('CANCELLED'))
      }
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness(
      [{q: '问', a: '界面流式片段', steps: ['生成回复']}],
      fetchImpl,
    )
    state.persisted = [persisted('落库完整正文')]
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    run.stopping = true
    run.text = '界面流式片段'
    run.assistantMessageId = 'assistant-1'
    state.current = run

    await requestCancel(run, deps)

    expect(calls).toEqual([
      {url: '/api/runs/run-1/cancel', method: 'POST'},
      {url: '/api/runs/run-1', method: 'GET'},
    ])
    expect(state.messageLoads).toBe(1)
    expect(state.turns[0].a).toBe('落库完整正文')
    expect(run.text).toBe('落库完整正文')
    expect(state.turns[0]).toMatchObject({
      stopped: true,
      finished: 0,
      pendingReply: false,
    })
    expect(run.terminal).toBe(true)
    expect(state.current).toBeNull()
    expect(state.ended).toBe(1)
    expect(state.notices).toEqual([])
  })

  it('停止对账网络失败时保留当前文本并完成收尾，不阻塞卡死', async () => {
    const fetchImpl: FetchLike = async (url, init) => {
      if (url === '/api/runs/run-1/cancel' && init?.method === 'POST') {
        return jsonResponse({id: 'run-1', status: 'CANCELLED'})
      }
      throw new TypeError('fetch failed')
    }
    const {state, deps} = harness(
      [{q: '问', a: '当前已显示文本', steps: ['生成回复']}],
      fetchImpl,
    )
    deps.loadMessages = async () => {
      throw new TypeError('fetch failed')
    }
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    run.stopping = true
    run.text = '当前已显示文本'
    run.assistantMessageId = 'assistant-1'
    state.current = run

    await requestCancel(run, deps)

    expect(state.turns[0].a).toBe('当前已显示文本')
    expect(state.turns[0]).toMatchObject({
      stopped: true,
      finished: 0,
    })
    expect(run.terminal).toBe(true)
    expect(state.current).toBeNull()
    expect(state.ended).toBe(1)
  })

  it('停止返回非终态时保持当前流，若快照已终态则按快照收尾', async () => {
    const runningFetch: FetchLike = async (url, init) => {
      if (url === '/api/runs/run-1/cancel' && init?.method === 'POST') {
        return jsonResponse({id: 'run-1', status: 'RUNNING'})
      }
      if (url === '/api/runs/run-1') return jsonResponse(snapshot('RUNNING', null))
      throw new Error(`unexpected ${url}`)
    }
    const running = harness(
      [{q: '问', a: '仍在生成', steps: ['生成回复']}],
      runningFetch,
    )
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    run.stopping = true
    running.state.current = run

    await requestCancel(run, running.deps)

    expect(run.terminal).toBe(false)
    expect(running.state.current).toBe(run)
    expect(running.state.ended).toBe(0)
    expect(running.state.turns[0].stopped).toBeUndefined()
    expect(running.state.notices).toEqual([])

    const terminalFetch: FetchLike = async (url, init) => {
      if (url === '/api/runs/run-1/cancel' && init?.method === 'POST') {
        return jsonResponse({id: 'run-1', status: 'RUNNING'})
      }
      if (url === '/api/runs/run-1') return jsonResponse(snapshot('CANCELLED'))
      throw new Error(`unexpected ${url}`)
    }
    const terminal = harness([{q: '问', a: '流式片段', steps: ['生成回复']}], terminalFetch)
    terminal.state.persisted = [persisted('快照落库正文')]
    const raced = createActiveRun(1, 0)
    raced.runId = 'run-1'
    raced.stopping = true
    raced.assistantMessageId = 'assistant-1'
    terminal.state.current = raced

    await requestCancel(raced, terminal.deps)

    expect(terminal.state.turns[0].a).toBe('快照落库正文')
    expect(terminal.state.turns[0]).toMatchObject({stopped: true, finished: 0})
    expect(raced.terminal).toBe(true)
    expect(terminal.state.ended).toBe(1)
  })

  it('流终态下停止或需重对账时读取快照修正正文，不影响其他 turn', async () => {
    for (const flag of ['stopping', 'needsReconcile'] as const) {
      const fetchImpl: FetchLike = async url => {
        if (url === '/api/runs/run-1/events') {
          return sseResponse([
            runEvent(1, 'run.cancelled', {status: 'CANCELLED'}),
          ])
        }
        if (url === '/api/runs/run-1') return jsonResponse(snapshot('CANCELLED'))
        throw new Error(`unexpected ${url}`)
      }
      const {state, deps} = harness(
        [
          {q: '旧问', a: '旧答', steps: ['生成回复']},
          {q: '当前问', a: '流式未完整', steps: ['生成回复']},
        ],
        fetchImpl,
      )
      state.persisted = [persisted('落库完整正文')]
      const run = createActiveRun(1, 1)
      run.runId = 'run-1'
      run.assistantMessageId = 'assistant-1'
      run[flag] = true
      state.current = run

      await followFormalRun(run, deps)

      expect(state.turns[0]).toEqual({q: '旧问', a: '旧答', steps: ['生成回复']})
      expect(state.turns[1]).toMatchObject({
        q: '当前问',
        a: '落库完整正文',
        stopped: true,
        finished: 0,
      })
      expect(state.messageLoads).toBe(1)
      expect(run.terminal).toBe(true)
      expect(state.current).toBeNull()
    }
  })
})
