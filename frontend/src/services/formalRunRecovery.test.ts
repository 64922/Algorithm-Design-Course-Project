import {describe, expect, it} from 'vitest'
import type {ConversationMessage, FetchLike} from './conversations'
import type {Turn} from './demo'
import {
  createActiveRun,
  followFormalRun,
  startFormalRun,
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

function sseFrame(event: RunEvent): string {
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
}

function sseResponse(events: RunEvent[]): Response {
  const encoder = new TextEncoder()
  const payload = events.map(event => sseFrame(event)).join('')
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


describe('???????????', () => {
  it('缓冲过期重读执行、消息与当前计划后按快照序号续订且不重发 POST', async () => {
    const calls: Array<{url: string; method: string; lastEventId?: string}> = []
    let eventCall = 0
    const fetchImpl: FetchLike = async (url, init) => {
      const headers = (init?.headers ?? {}) as Record<string, string>
      calls.push({
        url,
        method: init?.method ?? 'GET',
        lastEventId: headers['Last-Event-ID'],
      })
      if (url === '/api/runs/run-1/events') {
        eventCall += 1
        if (eventCall === 1) {
          const notice = {
            event_id: 'run-1:2:resync',
            run_id: 'run-1',
            sequence: 2,
            type: 'resync.required',
            timestamp: '2026-12-20T03:00:00+00:00',
            payload: {reason: 'buffer_overflow', last_sequence: 2, status: 'RUNNING'},
          }
          return new Response(
            `id: run-1:2:resync\nevent: resync.required\ndata: ${JSON.stringify(notice)}\n\n`,
            {status: 200, headers: {'Content-Type': 'text/event-stream'}},
          )
        }
        return sseResponse([
          runEvent(6, 'message.delta', {message_id: 'assistant-1', text: '续订成功'}),
          runEvent(7, 'message.completed', {
            message_id: 'assistant-1',
            citations: [],
            status: 'COMPLETED',
          }),
          runEvent(8, 'run.completed', {
            status: 'COMPLETED',
            assistant_message_id: 'assistant-1',
          }),
        ])
      }
      if (url === '/api/runs/run-1') {
        return jsonResponse({...snapshot('RUNNING', null), last_sequence: 5})
      }
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness([{q: '问', a: '', steps: []}], fetchImpl)
    let planReads = 0
    deps.refreshPlan = async () => {
      planReads += 1
    }
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    state.current = run

    await followFormalRun(run, deps)

    expect(calls.map(call => `${call.method} ${call.url}`)).toEqual([
      'GET /api/runs/run-1/events',
      'GET /api/runs/run-1',
      'GET /api/runs/run-1/events',
      'GET /api/runs/run-1',
    ])
    expect(calls[2].lastEventId).toBe('run-1:5')
    expect(state.messageLoads).toBe(2)
    expect(planReads).toBe(1)
    expect(state.turns[0].a).toBe('续订成功')
    expect(run.terminal).toBe(true)
  })

  it('重同步快照回填助手消息 ID，刷新或重连后仍可保存反馈', async () => {
    let eventCall = 0
    const fetchImpl: FetchLike = async (url, _init) => {
      if (url === '/api/runs/run-1/events') {
        eventCall += 1
        if (eventCall === 1) {
          const notice = {
            event_id: 'run-1:2:resync',
            run_id: 'run-1',
            sequence: 2,
            type: 'resync.required',
            timestamp: '2026-12-20T03:00:00+00:00',
            payload: {reason: 'buffer_overflow', last_sequence: 2, status: 'RUNNING'},
          }
          return new Response(
            `id: run-1:2:resync\nevent: resync.required\ndata: ${JSON.stringify(notice)}\n\n`,
            {status: 200, headers: {'Content-Type': 'text/event-stream'}},
          )
        }
        return sseResponse([
          runEvent(3, 'run.completed', {status: 'COMPLETED'}),
        ])
      }
      if (url === '/api/runs/run-1') {
        return jsonResponse({...snapshot('RUNNING', 'assistant-1'), last_sequence: 2})
      }
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness([{q: '问', a: '', steps: []}], fetchImpl)
    state.persisted = [persisted('重同步已落库正文', 'COMPLETED')]
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    state.current = run

    await followFormalRun(run, deps)

    expect(run.assistantMessageId).toBe('assistant-1')
    expect(state.turns[0].assistantMessageId).toBe('assistant-1')
    expect(state.turns[0].a).toBe('重同步已落库正文')
    expect(state.turns[0].pendingReply).toBe(false)
  })

  it('失败快照的空白轮次恢复为可诊断错误且不伪造回复', async () => {
    const fetchImpl: FetchLike = async url => {
      if (url === '/api/runs/run-1/events') {
        const notice = {
          event_id: 'run-1:2:resync',
          run_id: 'run-1',
          sequence: 2,
          type: 'resync.required',
          timestamp: '2026-12-20T03:00:00+00:00',
          payload: {reason: 'buffer_overflow', last_sequence: 2, status: 'FAILED'},
        }
        return new Response(
          `id: run-1:2:resync\nevent: resync.required\ndata: ${JSON.stringify(notice)}\n\n`,
          {status: 200, headers: {'Content-Type': 'text/event-stream'}},
        )
      }
      if (url === '/api/runs/run-1') {
        return jsonResponse({...snapshot('FAILED', null), last_sequence: 2})
      }
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness([{q: '知识失败问题', a: '', steps: []}], fetchImpl)
    state.persisted = []
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    state.current = run

    await followFormalRun(run, deps)

    expect(state.turns[0].a).toBe('')
    expect(state.turns[0].pendingReply).toBe(false)
    expect(state.turns[0].assistantMessageId).toBeUndefined()
    expect(state.turns[0].error).toMatchObject({title: '模型服务不可用'})
  })

  it('断线重连只续订事件流并用 Last-Event-ID 去重，不重发原业务 POST', async () => {
    const posts: string[] = []
    let eventCall = 0
    const fetchImpl: FetchLike = async (url, init) => {
      if (url === '/api/conversations/conv-1/messages' && init?.method === 'POST') {
        posts.push(url)
        return jsonResponse(
          {message_id: 'user-1', run_id: 'run-1', status: 'PENDING'},
          202,
        )
      }
      if (url === '/api/runs/run-1') return jsonResponse(snapshot('RUNNING'))
      if (url === '/api/runs/run-1/events') {
        eventCall += 1
        if (eventCall === 1) {
          const encoder = new TextEncoder()
          let step = 0
          const stream = new ReadableStream<Uint8Array>({
            pull(controller) {
              if (step === 0) {
                step += 1
                controller.enqueue(
                  encoder.encode(
                    sseFrame(runEvent(1, 'run.started', {status: 'RUNNING'})),
                  ),
                )
                return
              }
              if (step === 1) {
                step += 1
                controller.enqueue(
                  encoder.encode(
                    sseFrame(
                      runEvent(2, 'message.delta', {
                        message_id: 'assistant-1',
                        text: '断线前',
                      }),
                    ),
                  ),
                )
                return
              }
              controller.error(new Error('network reset'))
            },
          })
          return new Response(stream, {
            status: 200,
            headers: {'Content-Type': 'text/event-stream'},
          })
        }
        const headers = (init?.headers ?? {}) as Record<string, string>
        expect(headers['Last-Event-ID']).toBe('run-1:2')
        return sseResponse([
          runEvent(3, 'message.delta', {
            message_id: 'assistant-1',
            text: '断线后',
          }),
          runEvent(4, 'run.completed', {
            status: 'COMPLETED',
            assistant_message_id: 'assistant-1',
          }),
        ])
      }
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness([], fetchImpl)
    deps.submitMessage = async () => {
      posts.push('/api/conversations/conv-1/messages')
      return {messageId: 'user-1', runId: 'run-1', status: 'PENDING'}
    }
    const run = createActiveRun(1, 0)
    state.current = run
    state.turns = [{q: '问', a: '', steps: []}]

    await startFormalRun(run, '问', deps)

    expect(posts).toHaveLength(1)
    expect(eventCall).toBe(2)
    expect(state.turns[0]).toMatchObject({a: '断线前断线后', pendingReply: false})
    expect(run.terminal).toBe(true)
  })

  it('丢失终态时按快照与落库正文收尾，不重新发送原 POST', async () => {
    let postCount = 0
    let eventCount = 0
    const fetchImpl: FetchLike = async (url, init) => {
      if (url === '/api/conversations/conv-1/messages' && init?.method === 'POST') {
        postCount += 1
        return jsonResponse(
          {message_id: 'user-1', run_id: 'run-1', status: 'PENDING'},
          202,
        )
      }
      if (url === '/api/runs/run-1/events') {
        eventCount += 1
        return new Response('', {
          status: 200,
          headers: {'Content-Type': 'text/event-stream'},
        })
      }
      if (url === '/api/runs/run-1') return jsonResponse(snapshot('COMPLETED'))
      throw new Error(`unexpected ${url}`)
    }
    const {state, deps} = harness(
      [{q: '问', a: '', steps: ['生成回复']}],
      fetchImpl,
    )
    state.persisted = [persisted('最终落库正文', 'COMPLETED')]
    deps.submitMessage = async () => {
      postCount += 1
      return {messageId: 'user-1', runId: 'run-1', status: 'PENDING'}
    }
    const run = createActiveRun(1, 0)
    state.current = run

    await startFormalRun(run, '问', deps)

    expect(postCount).toBe(1)
    expect(eventCount).toBeGreaterThanOrEqual(2)
    expect(state.turns[0]).toMatchObject({
      a: '最终落库正文',
      pendingReply: false,
      finished: 1,
    })
    expect(run.terminal).toBe(true)
  })

  it('编辑/重新生成版本运行提交到版本端点并记录版本元数据与助手消息 ID', async () => {
    let versionPosts = 0
    let normalPosts = 0
    const fetchImpl: FetchLike = async (url, init) => {
      if (url === '/api/runs/run-1/events') {
        return sseResponse([
          runEvent(1, 'run.started', {status: 'RUNNING'}),
          runEvent(2, 'message.delta', {
            message_id: 'assistant-2',
            text: '新版本回答',
          }),
          runEvent(3, 'run.completed', {
            status: 'COMPLETED',
            assistant_message_id: 'assistant-2',
          }),
        ])
      }
      throw new Error(`unexpected ${url} ${init?.method ?? ''}`)
    }
    const {state, deps} = harness(
      [
        {q: '旧问题', a: '旧回答', steps: [], pendingReply: false},
        {q: '后续', a: '后续回答', steps: [], pendingReply: false},
      ],
      fetchImpl,
    )
    deps.submitVersion = async (_entryKey, _messageId, input) => {
      versionPosts += 1
      expect(input.action).toBe('EDIT')
      expect(input.content).toBe('改后问题')
      return {
        messageId: 'user-2',
        runId: 'run-1',
        status: 'PENDING',
        turnId: 'u-1',
        versionPosition: 1,
        versionCount: 2,
      }
    }
    deps.submitMessage = async () => {
      normalPosts += 1
      throw new Error('不应调用普通消息提交')
    }
    const run = createActiveRun(1, 0)
    run.branchRequest = {targetMessageId: 'u-1', action: 'edit', content: '改后问题'}
    state.current = run
    state.turns = [{q: '改后问题', a: '', steps: []}]

    await startFormalRun(run, '改后问题', deps)

    expect(versionPosts).toBe(1)
    expect(normalPosts).toBe(0)
    expect(state.turns[0]).toMatchObject({
      q: '改后问题',
      a: '新版本回答',
      userMessageId: 'user-2',
      assistantMessageId: 'assistant-2',
      turnId: 'u-1',
      position: 1,
      pendingReply: false,
    })
    expect(state.turns[0].versions).toHaveLength(2)
    expect(run.terminal).toBe(true)
  })
})
