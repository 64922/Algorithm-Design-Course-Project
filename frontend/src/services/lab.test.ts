import {describe, expect, it, vi} from 'vitest'
import {ApiError, type FetchLike} from './conversations'
import {
  getConversationRetrieval,
  getConversationTrace,
  getExperimentDetail,
  labErrorMessage,
  listExperiments,
  previewNlpParse,
  searchRetrieval,
} from './lab'
import {
  parseConversationTrace,
  parseExperimentDetail,
  parseExperimentList,
  parseNlpParse,
} from './labProtocol'
import {parseRetrievalRead, parseRetrievalSearch} from './labRetrievalProtocol'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

const summaryRaw = {
  experiment_id: 'nlp-e0',
  experiment_group: 'nlp',
  label: 'E0',
  name: 'E0',
  description: null,
  status: 'completed',
  schema_version: 'railmind-experiment-run-v1',
  created_at: '2026-12-20T07:36:04+00:00',
  artifact_path: 'artifacts/experiments/nlp/e0',
  artifact_files: ['experiment_run.json'],
  version: 'e0-model',
  seed: 20261220,
  sample_count: 379,
  denominators: {sample_count: 379},
  config: {model_version: 'e0-model'},
  metrics: {intent_macro_f1: 0.9224},
  resources: {latency: {p95_ms: 4.5}, memory: null, models: null, environment: {python: '3.11'}},
}

const counterexampleRaw = {
  kind: 'NLP_ERROR',
  id: 'test:1',
  title: 'slot_spurious_entity',
  input: '想去杭州',
  expected: '意图 INFORM_CONSTRAINT；实体 无',
  predicted: '意图 INFORM_CONSTRAINT；实体 DESTINATION[0:2]=杭州',
  note: 'test',
}

const nlpRaw = {
  text: '明天从武汉到上海',
  session_time: '2026-12-20T02:00:00+00:00',
  timezone: 'Asia/Shanghai',
  mode: 'PREDICTED',
  real_prediction: true,
  rule_demo: false,
  model: {
    status: 'OK', execution: 'PREDICTED', reason: null, device: 'cuda',
    latency_ms: 12.5, artifact_version: 'e1', ran: true, degraded: false,
  },
  assistant: {status: 'NOT_NEEDED', reason: null, applied_fields: [], rejected_reasons: []},
  degraded: false,
  degraded_reasons: [],
  business_intents: ['SEARCH_TRAIN'],
  model_intents: ['INFORM_CONSTRAINT', 'REQUEST_TRAIN'],
  confidences: {INFORM_CONSTRAINT: 0.97, REQUEST_TRAIN: 0.91},
  thresholds: {INFORM_CONSTRAINT: 0.65},
  entities: [{type: 'DEPARTURE', start: 3, end: 5, text: '武汉'}],
  slots: [{
    op: 'SET', field: 'origin', value: {kind: 'CITY', name: '武汉'}, raw_text: '武汉',
    start: 3, end: 5, source: 'USER_EXPLICIT', proposed_by: 'RULE',
    object_key: 'PLAN', target: {kind: 'PLAN'}, revision: 1,
  }],
  missing_fields: [],
  next_question_fields: [],
  clarification_fields: [],
  conflicts: [],
  applied: true,
  state_diff: [{
    object_key: 'PLAN', field: 'origin', op: 'SET', previous_value: null,
    current_value: {kind: 'CITY', name: '武汉'}, changed: true, source: 'USER_EXPLICIT',
    raw_text: '武汉', start: 3, end: 5,
  }],
  previous_state_available: false,
  truncated: false,
}

const taskRaw = {
  task_id: 'first', tool: 'search_trains', display_text: '查询车次',
  depends_on: [], status: 'COMPLETED', started_at: '2026-12-20T02:00:00+00:00',
  finished_at: '2026-12-20T02:00:00.100000+00:00', duration_ms: 100.0,
  error_code: null, error_type: null, blocked_by: [], result_status: 'SUCCESS',
  item_count: 2, degraded: false, missing_fields: [], usage: null,
}

const traceRaw = {
  conversation_id: 'c1',
  available: true,
  reason: null,
  run: {
    run_id: 'r1',
    question: '查询武汉到上海车次',
    status: 'COMPLETED',
    started_at: '2026-12-20T02:00:00+00:00',
    finished_at: '2026-12-20T02:00:01+00:00',
    duration_ms: 1000.0,
    token_usage: {
      model: 'deepseek-mock', prompt_tokens: 12, completion_tokens: 5, total_tokens: 17,
    },
    error_code: null,
    tasks: [taskRaw],
  },
}

const retrievalAnalysisRaw = {
  status: 'SUCCESS',
  mode: 'REAL',
  degraded: false,
  degraded_reasons: [],
  reranked: true,
  original_query: '退票费怎么收？',
  resolved_query: '退票费怎么收',
  conditions: {},
  category: null,
  index_generation: 'g1',
  embedding_model: 'bge-small-zh-v1.5',
  queried_at: '2026-12-20T04:00:00+00:00',
  timings_ms: {
    lexical_ms: 0.2, vector_ms: 10.0, fusion_ms: 0.1,
    rerank_ms: 50.0, expansion_ms: 0.05, total_ms: 60.0,
  },
  sufficiency: {
    level: 'SUFFICIENT', sufficient: true, requires_clarification: false,
    missing_fields: [], reasons: ['证据可回答'], conflicts: [],
    official_lookup_url: 'https://www.12306.cn/',
  },
  trace: {
    bm25: [{rank: 1, chunk_id: 'c1', score: 3.2}],
    vector: [{rank: 1, chunk_id: 'c1', score: 0.9}],
    rrf: [{rank: 1, chunk_id: 'c1', rrf_score: 0.032, bm25_rank: 1, vector_rank: 1}],
    rerank: [{rank: 1, chunk_id: 'c1', score: 9.5, rrf_rank: 1}],
    reranked: true,
    final_chunk_ids: ['c1'],
  },
  evidence: [{
    chunk_id: 'c1', document_id: 'd1', version: '2026-12-20',
    title: '售票窗口退票', publisher: '12306', category: '退票',
    source_url: 'https://example.test', section: '问答 5', location: '问答 5',
    excerpt: '开车前退票费按 5% 计。', verified_at: '2026-12-20',
    verification_status: 'VERIFIED', rank: 1, rank_source: 'RERANK',
    rrf_rank: 1, bm25_rank: 1, vector_rank: 1, rerank_score: 9.5,
    expanded_from: null, expansion_reason: null, elapsed_ms: 60.0,
  }],
  error: null,
  run_id: 'r1',
}

describe('算法实验室只读协议解析', () => {
  it('解析实验列表/诊断与详情反例并转换 camelCase', () => {
    const list = parseExperimentList({
      items: [summaryRaw],
      diagnostics: [{code: 'EXPECTED_ARTIFACT_NOT_FOUND', path: null, experiment_id: 'planning-p0', message: '未找到'}],
    })
    expect(list.items[0].experimentId).toBe('nlp-e0')
    expect(list.items[0].sampleCount).toBe(379)
    expect(list.items[0].denominators.sample_count).toBe(379)
    expect(list.items[0].config.model_version).toBe('e0-model')
    expect(list.items[0].resources.latency).toEqual({p95_ms: 4.5})
    expect(list.diagnostics[0].experimentId).toBe('planning-p0')
    const detail = parseExperimentDetail({
      ...summaryRaw,
      counterexamples: {
        items: [counterexampleRaw], total: 1, limit: 20, offset: 0,
        source: 'error_cases.jsonl', available: true, reason: null,
      },
    })
    expect(detail.counterexamples.items[0].predicted).toContain('DESTINATION')
    expect(detail.counterexamples.available).toBe(true)
    for (const bad of [
      null,
      {...summaryRaw, extra: 1},
      {...summaryRaw, denominators: {x: 'bad'}},
      {...summaryRaw, artifact_files: 'nope'},
    ]) {
      expect(() => parseExperimentList({items: [bad], diagnostics: []})).toThrow(ApiError)
    }
    expect(() => parseExperimentList({items: []})).toThrow(ApiError)
    expect(() => parseExperimentDetail({...summaryRaw, counterexamples: {items: []}})).toThrow(ApiError)
  })

  it('解析真实预测与规则演示 NLP 视图且不伪造置信度', () => {
    const parsed = parseNlpParse(nlpRaw)
    expect(parsed.realPrediction).toBe(true)
    expect(parsed.model.execution).toBe('PREDICTED')
    expect(parsed.model.latencyMs).toBe(12.5)
    expect(parsed.confidences?.REQUEST_TRAIN).toBe(0.91)
    expect(parsed.entities[0]).toEqual({type: 'DEPARTURE', start: 3, end: 5, text: '武汉'})
    expect(parsed.slots[0].value).toEqual({kind: 'CITY', name: '武汉'})
    expect(parsed.stateDiff[0].previousValue).toBeNull()
    const ruleOnly = parseNlpParse({
      ...nlpRaw,
      mode: 'RULE_ONLY',
      real_prediction: false,
      rule_demo: true,
      model: {...nlpRaw.model, status: 'MISSING', execution: 'NOT_RUN', ran: false, degraded: true},
      degraded: true,
      degraded_reasons: ['LOCAL_MODEL_MISSING'],
      confidences: null,
      thresholds: null,
      model_intents: [],
      entities: [],
    })
    expect(ruleOnly.mode).toBe('RULE_ONLY')
    expect(ruleOnly.ruleDemo).toBe(true)
    expect(ruleOnly.confidences).toBeNull()
    expect(ruleOnly.entities).toEqual([])
    for (const bad of [
      {...nlpRaw, mode: 'UNKNOWN'},
      {...nlpRaw, confidences: {x: '0.9'}},
      {...nlpRaw, model: {...nlpRaw.model, execution: 'MAYBE'}},
      {...nlpRaw, extra: true},
      {...nlpRaw, entities: [{...nlpRaw.entities[0], extra: 1}]},
    ]) {
      expect(() => parseNlpParse(bad)).toThrow(ApiError)
    }
  })

  it('解析执行追踪任务 DAG、耗时与缺失 Token 为 null', () => {
    const trace = parseConversationTrace(traceRaw)
    expect(trace.available).toBe(true)
    expect(trace.run?.runId).toBe('r1')
    expect(trace.run?.tokenUsage?.totalTokens).toBe(17)
    expect(trace.run?.tasks[0].taskId).toBe('first')
    expect(trace.run?.tasks[0].durationMs).toBe(100)
    expect(trace.run?.tasks[0].dependsOn).toEqual([])
    const noToken = parseConversationTrace({
      ...traceRaw,
      available: false,
      reason: 'NO_RUNS',
      run: null,
    })
    expect(noToken.run).toBeNull()
    const unknownToken = parseConversationTrace({
      ...traceRaw,
      run: {
        ...traceRaw.run,
        token_usage: {
          model: 'deepseek-mock', prompt_tokens: null, completion_tokens: null, total_tokens: null,
        },
        tasks: [{...taskRaw, duration_ms: null, started_at: null, finished_at: null}],
      },
    })
    expect(unknownToken.run?.tokenUsage?.totalTokens).toBeNull()
    expect(unknownToken.run?.tasks[0].durationMs).toBeNull()
    for (const bad of [
      {...traceRaw, extra: 1},
      {...traceRaw, run: {...traceRaw.run, tasks: [{...taskRaw, extra: 1}]}},
      {...traceRaw, run: {...traceRaw.run, status: 1}},
    ]) {
      expect(() => parseConversationTrace(bad)).toThrow(ApiError)
    }
  })

  it('解析检索分析读取与诊断响应并拒绝未知枚举', () => {
    const read = parseRetrievalRead({
      conversation_id: 'c1', run_id: 'r1', available: true, reason: null,
      analysis: retrievalAnalysisRaw,
    })
    expect(read.analysis?.mode).toBe('REAL')
    expect(read.analysis?.timingsMs?.totalMs).toBe(60)
    expect(read.analysis?.trace?.bm25[0].chunkId).toBe('c1')
    expect(read.analysis?.evidence[0].rankSource).toBe('RERANK')
    const search = parseRetrievalSearch({query: '退票费怎么收？', analysis: retrievalAnalysisRaw})
    expect(search.query).toBe('退票费怎么收？')
    const empty = parseRetrievalRead({
      conversation_id: 'c1', run_id: null, available: false, reason: 'NO_RETRIEVAL', analysis: null,
    })
    expect(empty.analysis).toBeNull()
    const degraded = parseRetrievalSearch({
      query: 'x',
      analysis: {
        ...retrievalAnalysisRaw,
        mode: 'DEGRADED_RRF_FALLBACK',
        degraded: true,
        degraded_reasons: ['重排降级'],
        reranked: false,
        trace: {...retrievalAnalysisRaw.trace, rerank: null, reranked: false},
      },
    })
    expect(degraded.analysis.mode).toBe('DEGRADED_RRF_FALLBACK')
    expect(degraded.analysis.trace?.rerank).toBeNull()
    for (const bad of [
      {...retrievalAnalysisRaw, mode: 'MAGIC'},
      {...retrievalAnalysisRaw, timings_ms: {...retrievalAnalysisRaw.timings_ms, lexical_ms: -1}},
      {...retrievalAnalysisRaw, evidence: [{...retrievalAnalysisRaw.evidence[0], rank: 0}]},
      {...retrievalAnalysisRaw, extra: 1},
    ]) {
      expect(() => parseRetrievalSearch({query: 'q', analysis: bad})).toThrow(ApiError)
    }
  })

  it('服务函数可注入 fetch 并编码查询参数、传播 API 错误', async () => {
    const calls: {url: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({url: input, init})
      if (input === '/api/experiments') return jsonResponse({items: [], diagnostics: []})
      if (input.startsWith('/api/experiments/nlp-e0')) {
        return jsonResponse({...summaryRaw, counterexamples: {
          items: [], total: 0, limit: 5, offset: 1, source: null, available: false, reason: 'NO_COUNTEREXAMPLE_SOURCE',
        }})
      }
      if (input.startsWith('/api/lab/nlp/parse')) return jsonResponse(nlpRaw)
      if (input.includes('/trace')) return jsonResponse(traceRaw)
      if (input.startsWith('/api/lab/retrieval/search')) {
        return jsonResponse({query: '退票费怎么收？', analysis: retrievalAnalysisRaw})
      }
      if (input.includes('/retrieval')) {
        return jsonResponse({
          conversation_id: 'c1', run_id: 'r1', available: true, reason: null,
          analysis: retrievalAnalysisRaw,
        })
      }
      return jsonResponse({error: {code: 'NOT_FOUND', message: '不存在', retryable: false, request_id: 'r'}}, 404)
    }
    expect(await listExperiments(fetchImpl)).toEqual({items: [], diagnostics: []})
    const detail = await getExperimentDetail('nlp-e0', {limit: 5, offset: 1}, fetchImpl)
    expect(detail.counterexamples.offset).toBe(1)
    const nlp = await previewNlpParse('明天从武汉到上海', 'c 1', fetchImpl)
    expect(nlp.text).toContain('武汉')
    expect(calls.some(call => call.url === '/api/lab/nlp/parse?text=%E6%98%8E%E5%A4%A9%E4%BB%8E%E6%AD%A6%E6%B1%89%E5%88%B0%E4%B8%8A%E6%B5%B7&conversation_id=c+1')).toBe(true)
    const trace = await getConversationTrace('c1', 'r1', fetchImpl)
    expect(trace.run?.runId).toBe('r1')
    expect(calls.some(call => call.url === '/api/lab/conversations/c1/trace?run_id=r1')).toBe(true)
    const retrieval = await getConversationRetrieval('c1', 'r1', fetchImpl)
    expect(retrieval.analysis?.mode).toBe('REAL')
    const searched = await searchRetrieval('退票费怎么收？', fetchImpl)
    expect(searched.analysis.evidence[0].rank).toBe(1)
    expect(calls.every(call => call.init?.method === 'GET')).toBe(true)

    const failing: FetchLike = async () => jsonResponse(
      {error: {code: 'NOT_FOUND', message: '实验不存在', retryable: false, request_id: 'r'}}, 404,
    )
    await expect(listExperiments(failing)).rejects.toMatchObject({
      status: 404, code: 'NOT_FOUND', message: '实验不存在',
    })
    await expect(listExperiments(failing)).rejects.toBeInstanceOf(ApiError)
    expect(labErrorMessage(new Error('网络异常'))).toBe('网络异常')
    expect(labErrorMessage(null, '兜底')).toBe('兜底')
    const spy = vi.fn(async () => jsonResponse({items: [], diagnostics: []}))
    await listExperiments(spy)
    expect(spy).toHaveBeenCalledTimes(1)
  })
})
