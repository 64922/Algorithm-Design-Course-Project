import {describe, expect, it} from 'vitest'
import {
  getConversationBranches,
  restoreTurnsFromBranchView,
  selectConversationBranch,
  submitConversationVersion,
  updateConversationFeedback,
  type BranchView,
} from './branches'
import type {FetchLike} from './conversations'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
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

const branchItem = {
  turn_id: 'u-1',
  version_id: 'v-1',
  version_position: 0,
  version_count: 2,
  user_message_id: 'u-1',
  assistant_message_id: 'a-1',
  run_id: 'r-1',
  question: '第一问',
  answer: '旧回答',
  assistant_status: 'COMPLETED',
  run_status: 'COMPLETED',
  error_code: null,
  citations: [],
  feedback: 'UP',
  canvas: {plan_id: 'plan-a', revision: 2, mode: 1},
}

describe('分支视图服务适配', () => {
  it('读取分支视图并转换 snake_case 字段', async () => {
    const {calls, fetchImpl} = recorder(() =>
      jsonResponse({items: [branchItem]}),
    )
    const view = await getConversationBranches('conv-1', fetchImpl)
    expect(calls[0].url).toBe('/api/conversations/conv-1/branches')
    expect(calls[0].init?.method ?? 'GET').toBe('GET')
    expect(view.items[0]).toEqual({
      turnId: 'u-1',
      versionId: 'v-1',
      versionPosition: 0,
      versionCount: 2,
      userMessageId: 'u-1',
      assistantMessageId: 'a-1',
      runId: 'r-1',
      question: '第一问',
      answer: '旧回答',
      assistantStatus: 'COMPLETED',
      runStatus: 'COMPLETED',
      errorCode: null,
      citations: [],
      feedback: 'UP',
      canvas: {plan_id: 'plan-a', revision: 2, mode: 1},
    })
  })

  it('切换版本发送 turn_id、version_position 与当前画布快照', async () => {
    const {calls, fetchImpl} = recorder(() => jsonResponse({items: []}))
    await selectConversationBranch(
      'conv-1',
      {turnId: 'u-1', versionPosition: 1, canvas: {mode: 1}},
      fetchImpl,
    )
    expect(calls[0].url).toBe('/api/conversations/conv-1/branches/select')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      turn_id: 'u-1',
      version_position: 1,
      canvas: {mode: 1},
    })
  })

  it('提交编辑、重新生成和重试版本并返回版本位置', async () => {
    const {calls, fetchImpl} = recorder(() =>
      jsonResponse(
        {
          message_id: 'u-2',
          run_id: 'r-2',
          status: 'PENDING',
          turn_id: 'u-1',
          version_position: 1,
          version_count: 2,
        },
        202,
      ),
    )
    const edit = await submitConversationVersion(
      'conv-1',
      'u-1',
      {
        clientMessageId: 'c-edit',
        action: 'EDIT',
        content: '改后问题',
        source: 'text',
        canvas: {mode: 1},
      },
      fetchImpl,
    )
    expect(calls[0].url).toBe('/api/conversations/conv-1/messages/u-1/versions')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      client_message_id: 'c-edit',
      action: 'EDIT',
      content: '改后问题',
      source: 'text',
      canvas: {mode: 1},
    })
    expect(edit).toEqual({
      messageId: 'u-2',
      runId: 'r-2',
      status: 'PENDING',
      turnId: 'u-1',
      versionPosition: 1,
      versionCount: 2,
    })

    await submitConversationVersion(
      'conv-1',
      'u-1',
      {clientMessageId: 'c-retry', action: 'RETRY', source: 'text'},
      fetchImpl,
    )
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({
      client_message_id: 'c-retry',
      action: 'RETRY',
      source: 'text',
    })
  })

  it('持久化反馈到对应助手消息', async () => {
    const {calls, fetchImpl} = recorder(() =>
      jsonResponse({
        id: 'a-1',
        role: 'assistant',
        content: '旧回答',
        citations: [],
        status: 'COMPLETED',
        feedback: 'DOWN',
        created_at: '2026-12-20T03:00:01Z',
      }),
    )
    const updated = await updateConversationFeedback(
      'conv-1',
      'a-1',
      'DOWN',
      fetchImpl,
    )
    expect(calls[0].url).toBe('/api/conversations/conv-1/messages/a-1/feedback')
    expect(calls[0].init?.method).toBe('PATCH')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({value: 'DOWN'})
    expect(updated.feedback).toBe('DOWN')

    await updateConversationFeedback('conv-1', 'a-1', null, fetchImpl)
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({value: null})
  })

  it('把分支视图恢复为带版本、反馈、状态和画布快照的对话轮次', () => {
    const view: BranchView = {
      items: [
        {
          turnId: 'u-1',
          versionId: 'v-1',
          versionPosition: 0,
          versionCount: 2,
          userMessageId: 'u-1',
          assistantMessageId: 'a-1',
          runId: 'r-1',
          question: '第一问',
          answer: '旧回答',
          assistantStatus: 'COMPLETED',
          runStatus: 'COMPLETED',
          errorCode: null,
          citations: [],
          feedback: 'UP',
          canvas: {plan_id: 'plan-a', revision: 2, mode: 1},
        },
        {
          turnId: 'u-2',
          versionId: 'v-2',
          versionPosition: 0,
          versionCount: 1,
          userMessageId: 'u-2',
          assistantMessageId: 'a-2',
          runId: 'r-2',
          question: '第二问',
          answer: '部分回答',
          assistantStatus: 'CANCELLED',
          runStatus: 'CANCELLED',
          errorCode: null,
          citations: [],
          feedback: null,
          canvas: null,
        },
        {
          turnId: 'u-3',
          versionId: 'v-3',
          versionPosition: 0,
          versionCount: 1,
          userMessageId: 'u-3',
          assistantMessageId: null,
          runId: 'r-3',
          question: '第三问',
          answer: '',
          assistantStatus: null,
          runStatus: 'FAILED',
          errorCode: 'DEEPSEEK_NOT_CONFIGURED',
          citations: [],
          feedback: null,
          canvas: null,
        },
      ],
    }
    const turns = restoreTurnsFromBranchView(view)
    expect(turns.map(turn => [turn.q, turn.a])).toEqual([
      ['第一问', '旧回答'],
      ['第二问', '部分回答'],
      ['第三问', ''],
    ])
    expect(turns[0]).toMatchObject({
      turnId: 'u-1',
      userMessageId: 'u-1',
      assistantMessageId: 'a-1',
      runId: 'r-1',
      position: 0,
      vote: 1,
      pendingReply: false,
      canvas: {plan_id: 'plan-a', revision: 2, mode: 1},
    })
    expect(turns[0].versions).toHaveLength(2)
    expect(turns[1].versions).toBeUndefined()
    expect(turns[1].stopped).toBe(true)
    expect(turns[2].pendingReply).toBe(false)
    expect(turns[2].stopped).toBeUndefined()
    expect(turns[2].error).toEqual({
      title: '模型尚未配置',
      message: '尚未配置 DeepSeek 凭据，请检查后端配置后重试',
    })
  })

  it('失败或取消的空助手轮次恢复为可诊断状态而非待回复', () => {
    const view: BranchView = {
      items: [
        {
          turnId: 'u-failed',
          versionId: 'v-failed',
          versionPosition: 0,
          versionCount: 1,
          userMessageId: 'u-failed',
          assistantMessageId: null,
          runId: 'r-failed',
          question: '失败问题',
          answer: '',
          assistantStatus: null,
          runStatus: 'FAILED',
          errorCode: 'DEEPSEEK_TIMEOUT',
          citations: [],
          feedback: null,
          canvas: null,
        },
        {
          turnId: 'u-cancelled',
          versionId: 'v-cancelled',
          versionPosition: 0,
          versionCount: 1,
          userMessageId: 'u-cancelled',
          assistantMessageId: null,
          runId: 'r-cancelled',
          question: '取消问题',
          answer: '',
          assistantStatus: null,
          runStatus: 'CANCELLED',
          errorCode: null,
          citations: [],
          feedback: null,
          canvas: null,
        },
        {
          turnId: 'u-done',
          versionId: 'v-done',
          versionPosition: 0,
          versionCount: 1,
          userMessageId: 'u-done',
          assistantMessageId: null,
          runId: 'r-done',
          question: '无正文终态',
          answer: '',
          assistantStatus: null,
          runStatus: 'COMPLETED',
          errorCode: null,
          citations: [],
          feedback: null,
          canvas: null,
        },
      ],
    }
    const turns = restoreTurnsFromBranchView(view)
    expect(turns[0].pendingReply).toBe(false)
    expect(turns[0].error?.title).toBe('模型响应超时')
    expect(turns[0].error?.message).toContain('超时')
    expect(turns[1].pendingReply).toBe(false)
    expect(turns[1].stopped).toBe(true)
    expect(turns[1].error).toBeUndefined()
    expect(turns[2].pendingReply).toBe(false)
  })
})
