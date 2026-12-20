import {describe, expect, it} from 'vitest'
import {ApiError, type FetchLike} from './conversations'
import {getKnowledge, listKnowledge, toKnowledgeDetail, toKnowledgeList} from './knowledge'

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

const item = {
  id: '11111111-1111-1111-1111-111111111111',
  title: '学生',
  publisher: '中国铁路12306网站',
  category: '优惠与特殊票种',
  scope: '学生票常见问题',
  version: '2026-12-20',
  source_url: 'https://kyfw.12306.cn/otn/gonggao/student.html',
  effective_at: null,
  expires_at: null,
  verified_at: '2026-12-20',
  keywords: ['学生优惠票', '优惠资质核验'],
  available: true,
  unavailable_reason: null,
}

const chunk = {
  id: '22222222-2222-2222-2222-222222222222',
  parent_id: null,
  section: '常见问题 > 学生 > 问答 1',
  position: 1,
  location: '问答 1（原文段落 1-2）',
  content: '1. 新生如何通过线上购买学生票？\n第一步：需要使用新生本人身份信息注册铁路12306账户。',
  related_ids: ['33333333-3333-3333-3333-333333333333'],
}

const version = {
  id: '11111111-1111-1111-1111-111111111111',
  version: '2026-12-20',
  enabled: true,
  available: true,
  verified_at: '2026-12-20',
  effective_at: null,
  expires_at: null,
  unavailable_reason: null,
}

describe('铁路知识服务适配', () => {
  it('列出知识文档并转换 snake_case 字段，支持分类与中文检索编码', async () => {
    const {calls, fetchImpl} = recorder(
      jsonResponse({
        items: [item],
        categories: [
          {name: '购票服务', document_count: 1, available_count: 1},
          {name: '退票与改签', document_count: 2, available_count: 2},
        ],
        total: 1,
      }),
    )
    const result = await listKnowledge(
      {category: '退票与改签', q: '改签 50%'},
      fetchImpl,
    )
    expect(calls[0].url).toBe(
      '/api/knowledge?category=%E9%80%80%E7%A5%A8%E4%B8%8E%E6%94%B9%E7%AD%BE&q=%E6%94%B9%E7%AD%BE%2050%25',
    )
    expect(calls[0].init?.method).toBe('GET')
    expect(result).toEqual({
      items: [
        {
          id: item.id,
          title: '学生',
          publisher: '中国铁路12306网站',
          category: '优惠与特殊票种',
          scope: '学生票常见问题',
          version: '2026-12-20',
          sourceUrl: 'https://kyfw.12306.cn/otn/gonggao/student.html',
          effectiveAt: null,
          expiresAt: null,
          verifiedAt: '2026-12-20',
          keywords: ['学生优惠票', '优惠资质核验'],
          available: true,
          unavailableReason: null,
        },
      ],
      categories: [
        {name: '购票服务', documentCount: 1, availableCount: 1},
        {name: '退票与改签', documentCount: 2, availableCount: 2},
      ],
      total: 1,
    })
  })

  it('不带参数时请求 /api/knowledge，并支持历史版本参数', async () => {
    const listed = recorder(jsonResponse({items: [], categories: [], total: 0}))
    const empty = await listKnowledge({q: '   '}, listed.fetchImpl)
    expect(listed.calls[0].url).toBe('/api/knowledge')
    expect(empty.total).toBe(0)

    const detailResponse = recorder(
      jsonResponse({
        ...item,
        chunks: [chunk],
        versions: [version],
      }),
    )
    const detail = await getKnowledge(item.id, '2025-06-01', detailResponse.fetchImpl)
    expect(detailResponse.calls[0].url).toBe(
      `/api/knowledge/${item.id}?version=2025-06-01`,
    )
    expect(detail.chunks[0]).toEqual({
      id: chunk.id,
      parentId: null,
      section: chunk.section,
      position: 1,
      location: chunk.location,
      content: chunk.content,
      relatedIds: chunk.related_ids,
    })
    expect(detail.versions[0]).toEqual({
      id: version.id,
      version: '2026-12-20',
      enabled: true,
      available: true,
      verifiedAt: '2026-12-20',
      effectiveAt: null,
      expiresAt: null,
      unavailableReason: null,
    })
  })

  it('集中处理 404/422 错误体、网络失败与非法响应', async () => {
    const notFound = recorder(
      jsonResponse(
        {
          error: {
            code: 'NOT_FOUND',
            message: '指定版本的知识文档不存在',
            retryable: false,
            request_id: 'req-knowledge',
          },
        },
        404,
      ),
    )
    await expect(getKnowledge(item.id, 'bad', notFound.fetchImpl)).rejects.toMatchObject({
      name: 'ApiError',
      status: 404,
      code: 'NOT_FOUND',
      message: '指定版本的知识文档不存在',
      retryable: false,
      requestId: 'req-knowledge',
    })

    const invalidParam = recorder(
      jsonResponse(
        {error: {code: 'VALIDATION_ERROR', message: '请求参数不合法', retryable: false, request_id: ''}},
        422,
      ),
    )
    await expect(getKnowledge('not-a-uuid', undefined, invalidParam.fetchImpl)).rejects.toMatchObject({
      status: 422,
      code: 'VALIDATION_ERROR',
      message: '请求参数不合法',
    })

    const offline: FetchLike = async () => {
      throw new TypeError('fetch failed')
    }
    await expect(listKnowledge({}, offline)).rejects.toBeInstanceOf(ApiError)
    await expect(listKnowledge({}, offline)).rejects.toMatchObject({
      status: 0,
      code: 'NETWORK_ERROR',
      retryable: true,
    })

    expect(() => toKnowledgeList({items: []})).toThrow(ApiError)
    expect(() => toKnowledgeDetail({...item})).toThrow(ApiError)
  })
})
