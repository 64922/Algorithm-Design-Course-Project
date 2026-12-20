import {describe, expect, it} from 'vitest'
import {restoreTurnsFromMessages} from './conversationHistory'
import {
  ApiError,
  conversationGroup,
  createConversation,
  deleteConversation,
  getConversationMessages,
  isFormalRuntime,
  listConversations,
  newClientMessageId,
  postConversationMessage,
  renameConversation,
  type FetchLike,
} from './conversations'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

function recorder(response: Response) {
  const calls: Array<{url: string; init?: RequestInit}> = []
  const fetchImpl: FetchLike = async (url, init) => {
    calls.push({url, init})
    return response
  }
  return {calls, fetchImpl}
}

describe('会话服务适配', () => {
  it('仅 http/https 正式运行使用真实 REST 服务', () => {
    expect(isFormalRuntime({protocol: 'http:'})).toBe(true)
    expect(isFormalRuntime({protocol: 'https:'})).toBe(true)
    expect(isFormalRuntime({protocol: 'file:'})).toBe(false)
    expect(isFormalRuntime(undefined)).toBe(false)
  })

  it('列出会话并转换 snake_case 字段，支持中文搜索编码', async () => {
    const {calls, fetchImpl} = recorder(
      jsonResponse({
        items: [
          {
            id: '11111111-1111-1111-1111-111111111111',
            title: '武汉周末旅行',
            created_at: '2026-12-20T03:00:00+00:00',
            updated_at: '2026-12-20T04:00:00+00:00',
          },
        ],
      }),
    )
    const items = await listConversations('武汉 50%', fetchImpl)
    expect(calls[0].url).toBe('/api/conversations?q=%E6%AD%A6%E6%B1%89%2050%25')
    expect(calls[0].init?.method ?? 'GET').toBe('GET')
    expect(items).toEqual([
      {
        id: '11111111-1111-1111-1111-111111111111',
        title: '武汉周末旅行',
        createdAt: '2026-12-20T03:00:00+00:00',
        updatedAt: '2026-12-20T04:00:00+00:00',
      },
    ])
  })

  it('创建、重命名与删除会话使用约定请求', async () => {
    const created = recorder(
      jsonResponse(
        {
          id: '22222222-2222-2222-2222-222222222222',
          title: null,
          created_at: '2026-12-20T03:00:00Z',
          updated_at: '2026-12-20T03:00:00Z',
        },
        201,
      ),
    )
    const conversation = await createConversation(undefined, created.fetchImpl)
    expect(created.calls[0].url).toBe('/api/conversations')
    expect(created.calls[0].init?.method).toBe('POST')
    expect(created.calls[0].init?.body).toBe('{}')
    expect(conversation.title).toBeNull()

    const renamed = recorder(
      jsonResponse({
        id: conversation.id,
        title: '新的名称',
        created_at: '2026-12-20T03:00:00Z',
        updated_at: '2026-12-20T03:00:01Z',
      }),
    )
    const updated = await renameConversation(conversation.id, '新的名称', renamed.fetchImpl)
    expect(renamed.calls[0].url).toBe(`/api/conversations/${conversation.id}`)
    expect(renamed.calls[0].init?.method).toBe('PATCH')
    expect(JSON.parse(String(renamed.calls[0].init?.body))).toEqual({title: '新的名称'})
    expect(updated.title).toBe('新的名称')

    const deleted = recorder(new Response(null, {status: 204}))
    await expect(deleteConversation(conversation.id, deleted.fetchImpl)).resolves.toBeUndefined()
    expect(deleted.calls[0].url).toBe(`/api/conversations/${conversation.id}`)
    expect(deleted.calls[0].init?.method).toBe('DELETE')
  })

  it('读取消息并提交消息时遵守 snake_case 协议', async () => {
    const messages = recorder(
      jsonResponse({
        items: [
          {
            id: '33333333-3333-3333-3333-333333333333',
            role: 'user',
            content: '你好',
            citations: [],
            status: 'COMPLETED',
            feedback: null,
            created_at: '2026-12-20T03:00:00+00:00',
          },
        ],
      }),
    )
    const list = await getConversationMessages('conv-1', messages.fetchImpl)
    expect(messages.calls[0].url).toBe('/api/conversations/conv-1/messages')
    expect(list[0].createdAt).toBe('2026-12-20T03:00:00+00:00')
    expect(list[0].citations).toEqual([])

    const submitted = recorder(
      jsonResponse(
        {
          message_id: '44444444-4444-4444-4444-444444444444',
          run_id: '55555555-5555-5555-5555-555555555555',
          status: 'PENDING',
        },
        202,
      ),
    )
    const result = await postConversationMessage(
      'conv-1',
      {clientMessageId: 'client-1', content: '周末去上海', source: 'text'},
      submitted.fetchImpl,
    )
    expect(submitted.calls[0].url).toBe('/api/conversations/conv-1/messages')
    expect(submitted.calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(submitted.calls[0].init?.body))).toEqual({
      client_message_id: 'client-1',
      content: '周末去上海',
      source: 'text',
    })
    expect(result).toEqual({
      messageId: '44444444-4444-4444-4444-444444444444',
      runId: '55555555-5555-5555-5555-555555555555',
      status: 'PENDING',
    })
  })

  it('集中转换错误体与网络失败为中文本地错误', async () => {
    const failing = recorder(
      jsonResponse(
        {
          error: {
            code: 'CONFLICT',
            message: '同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试',
            retryable: false,
            request_id: 'req-1',
          },
        },
        409,
      ),
    )
    await expect(getConversationMessages('missing', failing.fetchImpl)).rejects.toMatchObject({
      name: 'ApiError',
      status: 409,
      code: 'CONFLICT',
      message: '同一客户端消息 ID 已用于不同内容，请更换消息 ID 后重试',
      retryable: false,
      requestId: 'req-1',
    })

    const offline: FetchLike = async () => {
      throw new TypeError('fetch failed')
    }
    await expect(listConversations('', offline)).rejects.toBeInstanceOf(ApiError)
    await expect(listConversations('', offline)).rejects.toMatchObject({
      status: 0,
      code: 'NETWORK_ERROR',
      retryable: true,
    })
  })

  it('按 Asia/Shanghai 日期分组：2～7 日前属于过去七天，超过 7 日不进入默认侧栏', () => {
    const now = new Date('2026-12-20T04:00:00Z') // 上海 2026-12-20 12:00
    expect(conversationGroup('2026-12-20T03:00:00Z', now)).toBe('今天')
    expect(conversationGroup('2026-12-19T16:30:00Z', now)).toBe('今天') // 上海 00:30
    expect(conversationGroup('2026-12-19T15:59:00Z', now)).toBe('昨天') // 上海前日 23:59
    expect(conversationGroup('2026-12-18T04:00:00Z', now)).toBe('过去七天') // 2 日前
    expect(conversationGroup('2026-12-13T15:59:00Z', now)).toBe('过去七天') // 上海 7 日前 23:59
    expect(conversationGroup('2026-12-12T16:00:00Z', now)).toBe('过去七天') // 上海 7 日前 00:00
    expect(conversationGroup('2026-12-12T15:59:00Z', now)).toBeNull() // 上海 8 日前 23:59
    expect(conversationGroup('2026-11-01T04:00:00Z', now)).toBeNull()
    expect(conversationGroup('invalid-date', now)).toBeNull()
  })

  it('恢复持久化消息时只展示已落库内容且不伪造助手回复', () => {
    const turns = restoreTurnsFromMessages([
      {
        id: 'm-1',
        role: 'user',
        content: '学生票怎么买？',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:00:00Z',
      },
      {
        id: 'm-2',
        role: 'user',
        content: '那毕业生呢？',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:01:00Z',
      },
    ])
    expect(turns).toEqual([
      {q: '学生票怎么买？', a: '', steps: [], pendingReply: true},
      {q: '那毕业生呢？', a: '', steps: [], pendingReply: true},
    ])
    expect(turns.every(turn => turn.a === '')).toBe(true)
  })

  it('恢复持久化消息时识别助手回复、取消与失败状态', () => {
    const turns = restoreTurnsFromMessages([
      {
        id: 'u-1',
        role: 'user',
        content: '第一问',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:00:00Z',
      },
      {
        id: 'a-1',
        role: 'assistant',
        content: '第一答',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:00:01Z',
      },
      {
        id: 'u-2',
        role: 'user',
        content: '第二问',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:00:02Z',
      },
      {
        id: 'a-2',
        role: 'assistant',
        content: '部分回答',
        citations: [],
        status: 'CANCELLED',
        feedback: null,
        createdAt: '2026-12-20T03:00:03Z',
      },
      {
        id: 'u-3',
        role: 'user',
        content: '第三问',
        citations: [],
        status: 'COMPLETED',
        feedback: null,
        createdAt: '2026-12-20T03:00:04Z',
      },
      {
        id: 'a-3',
        role: 'assistant',
        content: '超时前内容',
        citations: [],
        status: 'FAILED',
        feedback: null,
        createdAt: '2026-12-20T03:00:05Z',
      },
    ])
    expect(turns.map(turn => [turn.q, turn.a])).toEqual([
      ['第一问', '第一答'],
      ['第二问', '部分回答'],
      ['第三问', '超时前内容'],
    ])
    expect(turns[0].pendingReply).toBe(false)
    expect(turns[1].stopped).toBe(true)
    expect(turns[2].error?.title).toBe('上次回复未完成')
  })

  it('生成非空且不超过数据库长度限制的客户端消息 ID', () => {
    const first = newClientMessageId()
    const second = newClientMessageId()
    expect(first).toBeTruthy()
    expect(first.length).toBeLessThanOrEqual(128)
    expect(first).not.toBe(second)
  })
})
