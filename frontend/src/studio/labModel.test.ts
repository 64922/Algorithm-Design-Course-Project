import {describe, expect, it} from 'vitest'
import type {ExperimentDiagnostic, ExperimentItem} from '../services/lab'
import {
  buildAnnotationMarks,
  buildExperimentRows,
  formatDuration,
  formatMetric,
  formatValue,
  nlpModeLabel,
  retrievalModeLabel,
  taskStatusLabel,
  usageText,
} from './labModel'

function item(overrides: Partial<ExperimentItem>): ExperimentItem {
  return {
    experimentId: 'nlp-e0',
    experimentGroup: 'nlp',
    label: 'E0',
    name: 'E0',
    description: null,
    status: 'completed',
    schemaVersion: 'railmind-experiment-run-v1',
    createdAt: '2026-12-20T07:36:04+00:00',
    artifactPath: 'artifacts/experiments/nlp/e0',
    artifactFiles: ['experiment_run.json'],
    version: 'e0-model',
    seed: 20261220,
    sampleCount: 379,
    denominators: {sample_count: 379},
    config: {},
    metrics: {},
    resources: {latency: null, memory: null, models: null, environment: null},
    ...overrides,
  }
}

describe('算法实验室视图模型', () => {
  it('按 E/R/P 分组生成真实指标行并对缺失产物给出可诊断行', () => {
    const e0 = item({
      metrics: {
        intent_macro_f1: 0.922412,
        intent_exact_match_rate: 0.817942,
        entity_strict_micro_f1: 0.846154,
        latency: {p95_ms: 4.494},
        sample_count: 379,
      },
    })
    const rag = item({
      experimentId: 'rag-r0-r3',
      experimentGroup: 'rag',
      label: 'R0~R3',
      name: 'R0~R3',
      sampleCount: 30,
      metrics: {
        question_count: 30,
        splits: {
          all: {
            retrieval: {
              R3: {
                recall_at_5: 0.965278,
                mrr_at_5: 1.0,
                required_full_hit: {numerator: 23, denominator: 24},
              },
            },
          },
        },
        latency_ms: {R3: {p95_ms: 96.759}},
      },
    })
    const diagnostics: ExperimentDiagnostic[] = [{
      code: 'EXPECTED_ARTIFACT_NOT_FOUND',
      path: null,
      experimentId: 'planning-p0',
      message: '未找到对应实验产物（缺少 experiment_run.json）',
    }]
    const nlpRows = buildExperimentRows(0, [e0], [])
    expect(nlpRows.map(row => row.code)).toEqual(['E0', 'E1', 'E2', 'E3'])
    expect(nlpRows[0].found).toBe(true)
    expect(nlpRows[0].cells).toEqual(['0.9224', '0.8179', '0.8462', '4.494 ms', '379'])
    expect(nlpRows[1].found).toBe(false)
    expect(nlpRows[1].cells[0]).toBe('未找到实验产物')
    expect(nlpRows[1].diagnostic).toContain('experiment_run.json')

    const ragRows = buildExperimentRows(1, [rag], [])
    expect(ragRows.map(row => row.code)).toEqual(['R0', 'R1', 'R2', 'R3'])
    expect(ragRows[3].cells).toEqual(['0.9653', '1', '23/24', '96.759 ms', '30'])
    expect(ragRows[0].cells[0]).toBe('—')

    const planningRows = buildExperimentRows(2, [], diagnostics)
    expect(planningRows.every(row => !row.found)).toBe(true)
    expect(planningRows[0].diagnostic).toBe('未找到对应实验产物（缺少 experiment_run.json）')
    expect(buildExperimentRows(2, [item({
      experimentId: 'planning-p2',
      experimentGroup: 'planning',
      label: 'P2',
      metrics: {feasible_match_rate: 1, scenario_count: 12},
    })], [])[2].found).toBe(true)
  })

  it('格式化耗时、Token 缺失未知、状态与模式标签，不伪造数值', () => {
    expect(formatDuration(null)).toBe('未知')
    expect(formatDuration(123.456)).toBe('123.5 ms')
    expect(formatDuration(1500)).toBe('1.50 s')
    expect(formatMetric(null)).toBe('—')
    expect(formatMetric(0.965278)).toBe('0.9653')
    expect(usageText(null)).toBe('Token 未记录（未知）')
    expect(usageText({
      model: 'deepseek-mock', promptTokens: 12, completionTokens: null, totalTokens: null,
    })).toBe('deepseek-mock · 输入 12 · 输出 未知 · 合计 未知')
    expect(taskStatusLabel('SKIPPED')).toBe('已跳过')
    expect(taskStatusLabel('CANCELLED')).toBe('已取消')
    expect(nlpModeLabel('PREDICTED')).toContain('真实模型预测')
    expect(nlpModeLabel('RULE_ONLY')).toContain('规则演示')
    expect(nlpModeLabel('DEGRADED')).toContain('降级')
    expect(retrievalModeLabel('DEGRADED_RRF_FALLBACK')).toContain('RRF')
    expect(retrievalModeLabel('NO_EVIDENCE')).toContain('无依据')
    expect(formatValue({a: 1})).toBe('{"a":1}')
    expect(formatValue('x'.repeat(200))).toHaveLength(200)
  })

  it('实体/规则槽位半开区间标注只使用真实区间，越界不标', () => {
    const text = '明天从武汉到上海'
    const real = buildAnnotationMarks(
      text,
      [
        {type: 'DEPARTURE', start: 3, end: 5, text: '武汉'},
        {type: 'DESTINATION', start: 6, end: 99, text: '越界'},
      ],
      [],
      true,
    )
    expect(real).toEqual([{start: 3, end: 5, color: 0}])
    expect(text.slice(3, 5)).toBe('武汉')
    const rule = buildAnnotationMarks(
      text,
      [{type: 'DEPARTURE', start: 0, end: 2, text: '假实体'}],
      [{
        op: 'SET', field: 'departure_date', value: '2026-12-21', rawText: '明天',
        start: 0, end: 2, source: 'USER_EXPLICIT', proposedBy: 'RULE',
        objectKey: 'PLAN', target: {kind: 'PLAN'}, revision: 1,
      }, {
        op: 'SET', field: 'origin', value: '武汉', rawText: '', start: null, end: null,
        source: 'USER_EXPLICIT', proposedBy: 'RULE', objectKey: 'PLAN',
        target: {kind: 'PLAN'}, revision: 1,
      }],
      false,
    )
    expect(rule).toEqual([{start: 0, end: 2, color: 0}])
  })
})
