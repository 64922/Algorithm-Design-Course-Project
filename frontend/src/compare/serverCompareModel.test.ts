import {describe, expect, it} from 'vitest'
import {parseCanvasData} from '../services/canvas'
import {sampleComparableCanvasRaw, sampleComparisonRaw} from '../services/comparisonTestFixtures'
import {
  measureCombination, optionIndexForToken, parseSelectionText,
} from './serverCompareModel'

function comparable() {
  const canvas = parseCanvasData(sampleComparableCanvasRaw())
  const comparison = canvas.comparison
  if (!comparison) throw new Error('missing comparison')
  return {canvas, comparison}
}

describe('自定义组合校验与预算/时间/余票逻辑', () => {
  it('第一套去程与第二套返程组合合计 ¥1234、耗时含换乘、预算占用正确', () => {
    const {canvas, comparison} = comparable()
    const combo = measureCombination(canvas, comparison, [0, 1])
    expect(combo).not.toBeNull()
    expect(combo?.totalFen).toBe(123400)
    expect(combo?.perPassengerFen).toBe(61700)
    expect(combo?.minutes).toBe(480)
    expect(combo?.transfers).toBe(0)
    expect(combo?.leftFen).toBe(76600)
    expect(combo?.invalid).toBe('')
    expect(combo?.problem).toBe('')
    expect(combo?.segments.map(item => item.optionIndex)).toEqual([0, 1])
    expect(measureCombination(canvas, comparison, [0, 0])?.totalFen).toBe(134400)
    expect(measureCombination(canvas, comparison, [1, 1])?.totalFen).toBe(112400)
    expect(measureCombination(canvas, comparison, [2, 2])?.totalFen).toBe(147600)
    expect(measureCombination(canvas, comparison, [0])).toBeNull()
    expect(measureCombination(canvas, comparison, [0, 9])).toBeNull()
  })

  it('超出预算显示差额并禁止采用；未知余票、日期不符与主动停留校验', () => {
    const overCanvas = parseCanvasData(sampleComparableCanvasRaw({
      hard_budget: {amount_fen: 100000, scope: 'TRIP_TOTAL', segment_position: null},
    }))
    const overCombo = measureCombination(overCanvas, overCanvas.comparison!, [0, 1])
    expect(overCombo?.leftFen).toBe(-23400)
    expect(overCombo?.problem).toBe('超出预算 ¥234')

    const unknownRaw = sampleComparableCanvasRaw()
    const rawOption = unknownRaw.comparison!.options[1]
    rawOption.segments[1].legs[0].availability = 'UNKNOWN'
    rawOption.segments[1].legs[0].remaining = null
    const unknownCanvas = parseCanvasData(unknownRaw)
    const unknownCombo = measureCombination(unknownCanvas, unknownCanvas.comparison!, [0, 1])
    expect(unknownCombo?.problem).toContain('余票待核实')

    const dateRaw = sampleComparableCanvasRaw()
    const returnLeg = dateRaw.comparison!.options[0].segments[1].legs[0]
    returnLeg.departure_at = '2026-12-27T01:00:00Z'
    returnLeg.arrival_at = '2026-12-27T05:00:00Z'
    const dateCanvas = parseCanvasData(dateRaw)
    const dateCombo = measureCombination(dateCanvas, dateCanvas.comparison!, [0, 0])
    expect(dateCombo?.problem).toContain('日期与当前计划不一致')

    const stayRaw = sampleComparableCanvasRaw()
    ;(stayRaw.segments[0] as {constraints: Record<string, unknown>}).constraints.min_stay_minutes = 2000
    const stayCanvas = parseCanvasData(stayRaw)
    const stayCombo = measureCombination(stayCanvas, stayCanvas.comparison!, [0, 0])
    expect(stayCombo?.problem).toContain('主动停留不足 2000 分钟')

    const shortRaw = sampleComparableCanvasRaw()
    const shortOption = shortRaw.comparison!.options[0]
    const first = shortOption.segments[0].legs[0]
    shortOption.segments[0].legs = [
      {...first, destination_station: {station_code: 'NKH', name: '南京南', city: '南京'}},
      {
        ...first, position: 2, candidate_id: 'transfer-c', train_number: 'G999',
        origin_station: {station_code: 'NKH', name: '南京南', city: '南京'},
        departure_at: '2026-12-25T05:20:00Z', arrival_at: '2026-12-25T08:00:00Z',
        duration_minutes: 160,
      },
    ]
    const shortCanvas = parseCanvasData(shortRaw)
    const shortCombo = measureCombination(shortCanvas, shortCanvas.comparison!, [0, 0])
    expect(shortCombo?.problem).toContain('换乘不足 30 分钟')

    const waitRaw = sampleComparableCanvasRaw()
    const waitOption = waitRaw.comparison!.options[0]
    const waitFirst = waitOption.segments[0].legs[0]
    waitOption.segments[0].legs = [
      {...waitFirst, destination_station: {station_code: 'NKH', name: '南京南', city: '南京'}},
      {
        ...waitFirst, position: 2, candidate_id: 'transfer-d', train_number: 'G998',
        origin_station: {station_code: 'NKH', name: '南京南', city: '南京'},
        departure_at: '2026-12-25T06:00:00Z', arrival_at: '2026-12-25T08:00:00Z',
        duration_minutes: 120, price_fen: 10000,
      },
    ]
    const waitCanvas = parseCanvasData(waitRaw)
    const waitCombo = measureCombination(waitCanvas, waitCanvas.comparison!, [0, 0])
    expect(waitCombo?.problem).toBe('')
    expect(waitCombo?.transfers).toBe(1)
    expect(waitCombo?.minutes).toBe(660)
    expect(waitCombo?.totalFen).toBe((33600 + 10000 + 33600) * 2)
  })
})

describe('文字选择/组合解析', () => {
  it('解析第 N 套、最低价、最快与去返程组合', () => {
    const {comparison} = comparable()
    expect(optionIndexForToken(comparison, '第1套')).toBe(0)
    expect(optionIndexForToken(comparison, '第2套')).toBe(1)
    expect(optionIndexForToken(comparison, '最便宜')).toBe(1)
    expect(optionIndexForToken(comparison, '最快')).toBe(2)
    expect(optionIndexForToken(comparison, '综合推荐')).toBe(0)
    expect(optionIndexForToken(comparison, '第4套')).toBeNull()

    expect(parseSelectionText('第一套去程和第二套返程组合', comparison, 2)).toEqual({
      kind: 'combo', outbound: 0, ret: 1,
    })
    expect(parseSelectionText('第二套返程配第一套去程', comparison, 2)).toEqual({
      kind: 'combo', outbound: 0, ret: 1,
    })
    expect(parseSelectionText('我喜欢第一套方案的去程，但是第二套方案的返程更合适，帮我组合一下', comparison, 2))
      .toEqual({kind: 'combo', outbound: 0, ret: 1})
    expect(parseSelectionText('选最便宜的那个', comparison, 2)).toEqual({kind: 'single', index: 1})
    expect(parseSelectionText('采用第一套方案', comparison, 2)).toEqual({kind: 'single', index: 0})
    expect(parseSelectionText('选最快的', comparison, 2)).toEqual({kind: 'single', index: 2})
    const outOfRange = parseSelectionText('选第4套', comparison, 2)
    expect(outOfRange?.kind).toBe('ambiguous')
    if (outOfRange?.kind === 'ambiguous') expect(outOfRange.message).toContain('当前仅有 3 套')
    expect(parseSelectionText('推荐经济方案', comparison, 2)).toBeNull()
    expect(parseSelectionText('比较一下两套方案', comparison, 2)).toBeNull()
    expect(parseSelectionText('只选第一套去程', comparison, 2)).toEqual({
      kind: 'ambiguous', message: '请说明去程和返程分别采用第几套。',
    })
    expect(parseSelectionText('第一套去程和第二套返程组合', comparison, 3)?.kind).toBe('ambiguous')

    const blocked = parseCanvasData(sampleComparableCanvasRaw({
      comparison: sampleComparisonRaw({
        adoptable: false, unavailable_reason: '方案结果已过期，请重新查询或对比方案后再采用。',
      }),
    }))
    expect(blocked.comparison?.adoptable).toBe(false)
  })
})
