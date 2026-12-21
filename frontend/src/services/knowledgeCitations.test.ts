import {describe, expect, it} from 'vitest'
import type {FetchLike} from './conversations'
import {parseCitationsSafe, toCitation} from './citations'
import {restoreTurnsFromBranchView, type BranchView} from './branches'
import {createActiveRun, handleRunEvent, type ActiveRun, type FormalRunDeps} from './formalRun'
import {askKnowledge} from './knowledge'
import type {Turn} from './demo'

const citationWire = {
  index: 1,
  evidence_id: 'E1',
  chunk_id: '22222222-2222-2222-2222-222222222222',
  document_id: '11111111-1111-1111-1111-111111111111',
  version: '2026-12-20',
  title: '售票窗口退票',
  publisher: '中国铁路12306网站',
  category: '退票与改签',
  source_url: 'https://kyfw.12306.cn/otn/gonggao/windowRefund.html',
  section: '常见问题 > 售票窗口退票 > 问答 5：退票费怎么收？',
  location: '问答 5（原文段落 1-3）',
  excerpt: '开车前48小时以上的按票价5%计。',
  verified_at: '2026-12-20',
  available: true,
  unavailable_reason: null,
  reader_url: '/api/knowledge/11111111-1111-1111-1111-111111111111?version=2026-12-20',
}

const citation = {
  index: 1,
  evidenceId: 'E1',
  chunkId: '22222222-2222-2222-2222-222222222222',
  documentId: '11111111-1111-1111-1111-111111111111',
  version: '2026-12-20',
  title: '售票窗口退票',
  publisher: '中国铁路12306网站',
  category: '退票与改签',
  sourceUrl: 'https://kyfw.12306.cn/otn/gonggao/windowRefund.html',
  section: '常见问题 > 售票窗口退票 > 问答 5：退票费怎么收？',
  location: '问答 5（原文段落 1-3）',
  excerpt: '开车前48小时以上的按票价5%计。',
  verifiedAt: '2026-12-20',
  available: true,
  unavailableReason: null,
  readerUrl: '/api/knowledge/11111111-1111-1111-1111-111111111111?version=2026-12-20',
}

const askWire = {
  answer: '开车前48小时以上按票价5%计 [1](#ref1)',
  citations: [citationWire],
  status: 'ANSWERED',
  reason_code: null,
  official_lookup_url: 'https://www.12306.cn/',
  resolution: {
    original_query: '开车前48小时以上退票费怎么收？',
    resolved_query: '开车前48小时以上退票费怎么收？',
    topic: 'REFUND',
    topic_label: '退票',
    subtopic: 'FEE',
    conditions: {policy_topic: 'REFUND'},
    subject_terms: ['退票费', '退票'],
    negation: [],
    time_terms: ['开车前48小时以上'],
    followed_from: null,
    carried_context: [],
    topic_changed: false,
    cleared_context: [],
    is_followup: false,
    is_knowledge: true,
    explanation: ['保留用户原问题'],
  },
  validation: {
    citation_existence: {
      checked: true,
      valid: true,
      referenced_ids: ['E1'],
      invalid_ids: [],
      provided_ids: ['E1', 'E2'],
    },
    conclusion_support: {
      checked: true,
      supported: true,
      violations: [],
      numbers_checked: ['48小时', '5%'],
    },
    blocked_reasons: [],
  },
  sufficiency: {
    level: 'SUFFICIENT',
    sufficient: true,
    requires_clarification: false,
    missing_fields: [],
    reasons: ['检索到可引用证据'],
    conflicts: [],
    official_lookup_url: 'https://www.12306.cn/',
  },
  missing_fields: [],
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

describe('可信引用视图与服务解析', () => {
  it('转换后端引用对象为 camelCase 并安全过滤损坏引用', () => {
    expect(toCitation(citationWire)).toEqual(citation)
    expect(() => toCitation({...citationWire, document_id: 1})).toThrowError(
      /引用|引用对象|document_id/,
    )
    expect(parseCitationsSafe([citationWire, {}, null, 'bad'])).toEqual([citation])
  })

  it('知识页独立提问调用 POST /api/knowledge/ask 并解析答复、引用与校验结果', async () => {
    const calls: Array<{url: string; init?: RequestInit}> = []
    const fetchImpl: FetchLike = async (url, init) => {
      calls.push({url, init})
      return jsonResponse(askWire)
    }
    const result = await askKnowledge(
      {
        question: '开车前48小时以上退票费怎么收？',
        history: [{role: 'user', content: '退票费怎么收？'}],
      },
      fetchImpl,
    )
    expect(calls[0].url).toBe('/api/knowledge/ask')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      question: '开车前48小时以上退票费怎么收？',
      history: [{role: 'user', content: '退票费怎么收？'}],
    })
    expect(result).toEqual({
      answer: askWire.answer,
      citations: [citation],
      status: 'ANSWERED',
      reasonCode: null,
      officialLookupUrl: 'https://www.12306.cn/',
      resolution: {
        originalQuery: '开车前48小时以上退票费怎么收？',
        resolvedQuery: '开车前48小时以上退票费怎么收？',
        topic: 'REFUND',
        topicLabel: '退票',
        subtopic: 'FEE',
        conditions: {policy_topic: 'REFUND'},
        subjectTerms: ['退票费', '退票'],
        negation: [],
        timeTerms: ['开车前48小时以上'],
        followedFrom: null,
        carriedContext: [],
        topicChanged: false,
        clearedContext: [],
        isFollowup: false,
        isKnowledge: true,
        explanation: ['保留用户原问题'],
      },
      validation: {
        citationExistence: {
          checked: true,
          valid: true,
          referencedIds: ['E1'],
          invalidIds: [],
          providedIds: ['E1', 'E2'],
        },
        conclusionSupport: {
          checked: true,
          supported: true,
          violations: [],
          numbersChecked: ['48小时', '5%'],
        },
        blockedReasons: [],
      },
      sufficiency: {
        level: 'SUFFICIENT',
        sufficient: true,
        requiresClarification: false,
        missingFields: [],
        reasons: ['检索到可引用证据'],
        conflicts: [],
        officialLookupUrl: 'https://www.12306.cn/',
      },
      missingFields: [],
    })
  })

  it('知识问答依赖失败返回可诊断错误且不伪造引用', async () => {
    const failed: FetchLike = async () =>
      jsonResponse(
        {
          error: {
            code: 'SERVICE_UNAVAILABLE',
            message: '尚未配置 DeepSeek 凭据，请检查后端配置后重试',
            retryable: true,
            request_id: 'req-ask',
          },
        },
        503,
      )
    await expect(
      askKnowledge({question: '退票费怎么收？'}, failed),
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 503,
      code: 'SERVICE_UNAVAILABLE',
      retryable: true,
      message: '尚未配置 DeepSeek 凭据，请检查后端配置后重试',
    })
    const invalid: FetchLike = async () => jsonResponse({answer: 1})
    await expect(
      askKnowledge({question: '退票费怎么收？'}, invalid),
    ).rejects.toMatchObject({code: 'INVALID_RESPONSE'})
  })

  it('分支视图恢复消息引用，切换版本后引用随旧版本恢复', () => {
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
          question: '开车前48小时以上退票费怎么收？',
          answer: '旧回答 [1](#ref1)',
          assistantStatus: 'COMPLETED',
          runStatus: 'COMPLETED',
          errorCode: null,
          citations: [citation],
          feedback: null,
          canvas: null,
        },
      ],
    }
    const turns = restoreTurnsFromBranchView(view)
    expect(turns[0].citations).toEqual([citation])
  })

  it('message.completed 或快照持久化恢复时把经校验引用写入当前轮次', () => {
    const state = {
      current: null as ActiveRun | null,
      turns: [{q: '问', a: '', steps: []}] as Turn[],
      step: -1,
      ended: 0,
      notices: [] as string[],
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
      loadMessages: async () => [],
      notify: message => state.notices.push(message),
      activeKey: () => 1,
    }
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    state.current = run
    handleRunEvent(
      run,
      {
        eventId: 'run-1:1',
        runId: 'run-1',
        sequence: 1,
        type: 'message.completed',
        timestamp: '2026-12-20T03:00:00+00:00',
        payload: {
          message_id: 'assistant-1',
          citations: [citationWire],
          status: 'COMPLETED',
        },
      },
      deps,
    )
    expect(state.turns[0].citations).toEqual([citation])
    expect(state.turns[0].assistantMessageId).toBe('assistant-1')
  })
})
