import {describe, expect, it} from 'vitest'
import {parseCanvasData} from './canvas'
import {parseComparison} from './comparisonProtocol'
import {sampleCanvasRaw} from './canvasTestFixtures'
import {
  sampleComparableCanvasRaw,
  sampleComparisonOptionRaw,
  sampleComparisonRaw,
} from './comparisonTestFixtures'

describe('CanvasData.comparison 严格解析', () => {
  it('旧画布无 comparison 时解析为 null，新画布解析为 camelCase', () => {
    const legacy = parseCanvasData(sampleCanvasRaw())
    expect(legacy.comparison).toBeNull()
    expect(parseCanvasData(sampleComparableCanvasRaw({comparison: null})).comparison).toBeNull()
    expect(parseCanvasData(sampleComparableCanvasRaw({comparison: undefined})).comparison).toBeNull()

    const canvas = parseCanvasData(sampleComparableCanvasRaw())
    const comparison = canvas.comparison
    expect(comparison).not.toBeNull()
    expect(comparison?.resultSetId).toBe('99999999-9999-9999-9999-999999999999')
    expect(comparison?.planId).toBe('11111111-1111-1111-1111-111111111111')
    expect(comparison?.revision).toBe(1)
    expect(comparison?.profile).toBe('COMPREHENSIVE')
    expect(comparison?.status).toBe('RECOMMENDED')
    expect(comparison?.feasibleCount).toBe(3)
    expect(comparison?.paretoOptionIds).toHaveLength(3)
    expect(comparison?.adoptable).toBe(true)
    expect(comparison?.unavailableReason).toBeNull()
    expect(comparison?.expiresAt).toBe('2026-12-20T02:30:00Z')
    expect(comparison?.options).toHaveLength(3)
    const first = comparison!.options[0]
    expect(first.optionId).toBe('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa')
    expect(first.tags).toEqual(['COMPREHENSIVE'])
    expect(first.totalPriceFen).toBe(134400)
    expect(first.perPassengerTotalFen).toBe(67200)
    expect(first.comprehensiveScore).toBe(80)
    expect(first.priceDifferenceFen).toBe(0)
    expect(first.durationDifferenceMinutes).toBe(0)
    expect(first.adoptable).toBe(true)
    expect(first.unavailableReason).toBeNull()
    expect(first.scoreBreakdowns).toHaveLength(4)
    expect(first.scoreBreakdowns[0].profile).toBe('COMPREHENSIVE')
    expect(first.scoreBreakdowns[0].totalScore).toBe(80)
    expect(first.scoreBreakdowns[0].dimensions).toHaveLength(5)
    expect(first.scoreBreakdowns[0].dimensions[0]).toEqual({
      dimension: 'PRICE', utility: 0.8, weightPercent: 35, weightedPoints: 28,
    })
    expect(first.reasons[0].message).toBe('方案 1')
    expect(first.segments).toHaveLength(2)
    expect(first.segments[0].originCity).toBe('武汉')
    expect(first.segments[0].legs[0].trainNumber).toBe('G101')
    expect(first.segments[0].legs[0].originStation.stationCode).toBe('WHN')
    expect(first.segments[0].legs[0].priceFen).toBe(33600)
    expect(first.segments[0].legs[0].remaining).toBe(20)
  })

  it('解析 relaxation 展示所需字段', () => {
    const raw = sampleComparableCanvasRaw({
      comparison: sampleComparisonRaw({
        status: 'NO_SOLUTION',
        options: [],
        adoptable: false,
        unavailable_reason: '当前没有可行推荐方案（预算至少增加 ¥224.00）',
        relaxation: {
          data_sufficient: true,
          suggestions: [{
            changed_condition_count: 1,
            changes: [{
              kind: 'INCREASE_BUDGET', unit: 'MONEY_FEN', delta: 22400, field: 'hard_budget',
              segment_position: null, previous_value: '90000', relaxed_value: '112400', message: '增加预算',
            }],
            unit_summaries: ['预算至少增加 ¥224.00'],
            resulting_feasible_option_ids: ['aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'],
            message: '建议增加预算',
          }],
          minimum_budget_increment_fen: 22400,
          minimum_time_adjustment_minutes: null,
          budget_increment_display: '¥224.00',
          time_adjustment_display: null,
          notes: ['仅作建议'],
        },
      }),
    })
    const parsed = parseCanvasData(raw).comparison
    expect(parsed?.status).toBe('NO_SOLUTION')
    expect(parsed?.adoptable).toBe(false)
    expect(parsed?.unavailableReason).toContain('¥224.00')
    expect(parsed?.relaxation?.minimumBudgetIncrementFen).toBe(22400)
    expect(parsed?.relaxation?.budgetIncrementDisplay).toBe('¥224.00')
    expect(parsed?.relaxation?.suggestions[0].message).toBe('建议增加预算')
    expect(parsed?.relaxation?.suggestions[0].unitSummaries).toEqual(['预算至少增加 ¥224.00'])
  })

  it('拒绝未知字段、非法枚举、损坏数字与超限候选', () => {
    const base = sampleComparableCanvasRaw()
    const bad: unknown[] = [
      sampleComparableCanvasRaw({comparison: {...sampleComparisonRaw(), extra: 1}}),
      sampleComparableCanvasRaw({comparison: sampleComparisonRaw({profile: 'BAD'})}),
      sampleComparableCanvasRaw({comparison: sampleComparisonRaw({status: 'BAD'})}),
      sampleComparableCanvasRaw({comparison: sampleComparisonRaw({adoptable: 'yes'})}),
      sampleComparableCanvasRaw({comparison: sampleComparisonRaw({result_set_id: 1})}),
    ]
    // 两套合法，一套/零套也合法；分别构造非法项。
    const option0 = sampleComparisonOptionRaw(0, 33600)
    const badOption = [
      {...option0, unknown: 1},
      {...option0, tags: ['UNKNOWN_TAG']},
      {...option0, comprehensive_score: 101},
      {...option0, total_price_fen: -1},
      {...option0, price_difference_fen: 1.5},
      {...option0, score_breakdowns: [{...option0.score_breakdowns[0], profile: 'BAD'}]},
      {
        ...option0,
        score_breakdowns: [{
          ...option0.score_breakdowns[0],
          dimensions: option0.score_breakdowns[0].dimensions.slice(0, 4),
        }],
      },
      {...option0, segments: []},
      {
        ...option0,
        segments: [{
          ...option0.segments[0],
          legs: [option0.segments[0].legs[0], option0.segments[0].legs[0], option0.segments[0].legs[0]],
        }],
      },
    ]
    for (const option of badOption) {
      bad.push(sampleComparableCanvasRaw({
        comparison: sampleComparisonRaw({options: [option]}),
      }))
    }
    bad.push(sampleComparableCanvasRaw({
      comparison: sampleComparisonRaw({
        options: [
          option0,
          sampleComparisonOptionRaw(1, 28100),
          sampleComparisonOptionRaw(2, 36900),
          {...option0, option_id: 'dddddddd-dddd-dddd-dddd-dddddddddddd'},
        ],
      }),
    }))
    for (const value of bad) {
      expect(() => parseCanvasData(value), JSON.stringify(value).slice(0, 200)).toThrow()
    }
    expect(parseComparison(null)).toBeNull()
    expect(parseComparison(undefined)).toBeNull()
    expect(parseCanvasData(sampleComparableCanvasRaw()).comparison?.options[1].tags).toEqual(['CHEAPEST'])
    expect(base.comparison).toBeDefined()
  })
})
