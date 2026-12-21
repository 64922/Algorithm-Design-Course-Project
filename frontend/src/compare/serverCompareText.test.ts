import {describe, expect, it} from 'vitest'
import {parseCanvasData} from '../services/canvas'
import {sampleComparableCanvasRaw} from '../services/comparisonTestFixtures'
import {
  combinationNotice, interpretCompareText, isFuzzyTimeText, warningFor,
  type CompareTextDeps,
} from './serverCompareText'

function comparable() {
  const canvas = parseCanvasData(sampleComparableCanvasRaw())
  const comparison = canvas.comparison
  if (!comparison) throw new Error('missing comparison')
  return {canvas, comparison}
}

function deps(overrides: Partial<CompareTextDeps> = {}) {
  const {canvas, comparison} = comparable()
  const calls = {
    notices: [] as string[],
    score: [] as boolean[],
    cleared: 0,
    mixes: [] as number[][],
    lockSets: [] as number[][],
    adopted: [] as string[],
    combos: [] as number[][],
    retries: 0,
  }
  const state: CompareTextDeps & {current: number[]} = {
    canvas, comparison, mismatch: false, blocked: false, warning: '',
    rows: comparison.options, orderedSegments: canvas.segments,
    segmentCount: canvas.segments.length, locks: [], mix: [], current: [], custom: null,
    setScore: value => { calls.score.push(value) },
    clearSelection: () => { calls.cleared += 1 },
    setMix: value => { state.mix = value; calls.mixes.push(value) },
    setLocks: value => { state.locks = value; calls.lockSets.push(value) },
    clearSubmitError: () => undefined,
    notice: message => { calls.notices.push(message) },
    onRetry: () => { calls.retries += 1 },
    adoptOption: option => { calls.adopted.push(option.optionId) },
    adoptCombo: mix => { calls.combos.push(mix ?? state.current) },
    compose: (next, preferAdopt) => {
      calls.mixes.push(next)
      calls.combos.push(preferAdopt ? [...next, 1] : [...next, 0])
      return true
    },
    ...overrides,
  }
  return {state, calls}
}

describe('正式对比文字解释器与后端规则一致', () => {
  it('模糊时间先澄清，不误伤推荐与普通聊天；规则与后端 comparison_planning 对齐', () => {
    expect(isFuzzyTimeText('选最便宜的那个，但是返程不要太晚')).toBe(true)
    expect(isFuzzyTimeText('晚一点回来')).toBe(true)
    expect(isFuzzyTimeText('返程18点以后出发')).toBe(false)
    const fuzzy = deps()
    expect(interpretCompareText('选最便宜的那个，但是返程不要太晚', fuzzy.state)).toBe(true)
    expect(fuzzy.calls.notices).toEqual(['请给出具体到站或出发时刻，我再帮你核对。'])
    expect(fuzzy.calls.adopted).toEqual([])
    const recommend = deps()
    expect(interpretCompareText('推荐经济方案', recommend.state)).toBe(false)
    const chat = deps()
    expect(interpretCompareText('今天天气怎么样', chat.state)).toBe(false)
  })

  it('评分、锁定/解锁、取消组合与重试走同一视图状态与重试回调', () => {
    const score = deps()
    expect(interpretCompareText('为什么推荐这一套', score.state)).toBe(true)
    expect(score.calls.score).toEqual([true])
    expect(score.calls.notices).toEqual(['已展开五项评分依据。'])

    const lock = deps()
    expect(interpretCompareText('锁定去程', lock.state)).toBe(true)
    expect(lock.calls.mixes).toEqual([[0, 0]])
    expect(lock.calls.lockSets).toEqual([[0]])
    expect(lock.state.locks).toEqual([0])
    expect(interpretCompareText('解锁返程', lock.state)).toBe(true)
    expect(lock.calls.notices).toContain('已解锁返程。')

    const cancel = deps()
    expect(interpretCompareText('取消组合', cancel.state)).toBe(true)
    expect(cancel.calls.cleared).toBe(1)
    expect(cancel.calls.notices).toEqual(['已取消组合。'])

    const retry = deps({comparison: null})
    expect(interpretCompareText('重新比较', retry.state)).toBe(true)
    expect(retry.calls.retries).toBe(1)
  })

  it('选择/组合采用与后端采用语义一致；锁定、不一致与不可采用不误选', () => {
    const combo = deps()
    expect(interpretCompareText('第一套去程和第二套返程组合', combo.state)).toBe(true)
    expect(combo.calls.mixes).toEqual([[0, 1]])
    expect(combo.calls.combos).toEqual([[0, 1, 0]])

    const adoptCombo = deps()
    expect(interpretCompareText('第一套去程和第二套返程，就用这个组合', adoptCombo.state)).toBe(true)
    expect(adoptCombo.calls.mixes).toEqual([[0, 1]])
    expect(adoptCombo.calls.combos).toEqual([[0, 1, 1]])

    const single = deps()
    expect(interpretCompareText('采用第二套方案', single.state)).toBe(true)
    expect(single.calls.adopted).toEqual([single.state.rows[1].optionId])

    const locked = deps({current: [0, 0], locks: [0]})
    expect(interpretCompareText('采用第二套方案', locked.state)).toBe(true)
    expect(locked.calls.adopted).toEqual([])
    expect(locked.calls.notices).toEqual(['需要替换的行程段已锁定，请先解锁。'])

    const mismatch = deps({mismatch: true})
    expect(interpretCompareText('采用第一套方案', mismatch.state)).toBe(true)
    expect(mismatch.calls.notices).toEqual(['方案对比结果与当前行程不一致，请重新对比后再选择。'])
    expect(mismatch.calls.adopted).toEqual([])

    const blocked = deps({blocked: true, warning: '方案结果已过期，请重新查询或对比方案后再采用。'})
    expect(interpretCompareText('采用第一套方案', blocked.state)).toBe(true)
    expect(blocked.calls.notices).toEqual([blocked.state.warning])
    expect(blocked.calls.adopted).toEqual([])

    const outOfRange = deps()
    expect(interpretCompareText('采用第4套方案', outOfRange.state)).toBe(true)
    expect(outOfRange.calls.notices[0]).toContain('当前仅有 3 套')
    expect(outOfRange.calls.adopted).toEqual([])
  })

  it('警告文案与组合合计保持既有展示', () => {
    const {canvas, comparison} = comparable()
    expect(warningFor(null)).toBe('暂无可比较候选，请先查询或重新规划方案。')
    expect(warningFor(comparison)).toBe('')
    expect(warningFor({...comparison, adoptable: false, unavailableReason: '过期'}))
      .toBe('过期')
    expect(combinationNotice(canvas, comparison, [0, 1])).toBe('已组合，合计 ¥1234，用时 8小时。')
  })
})
