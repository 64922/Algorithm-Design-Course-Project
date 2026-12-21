// 正式对比画布的文字解释器：与后端 comparison_planning 使用一致的模糊时间、选择与组合规则。
import {formatYuan, type CanvasComparison, type CanvasData, type ComparisonOption} from '../services/canvas'
import {durationMinutes, measureCombination, parseSelectionText, type ComboMeasure} from './serverCompareModel'

export const FUZZY_TIME_RE = /不要太晚|别太晚|晚一点|早一点|稍晚|稍早|太晚/
export const CONCRETE_TIME_RE = /\d{1,2}\s*[:：]\s*\d{2}|\d{1,2}\s*点/
export const COMPARE_CUE_RE = /为什么|评分|打分|锁定|解锁|组合|第[一二三四1234]|最便宜|便宜|最快|综合推荐|经济|时间优先|舒适|备选|采用|选择|选|就要|就用|就第|用第|重试|重新查询|重新比较|取消组合/
export const ADOPT_CUE_RE = /采用|选择|选|就要|就用|就第|用第|我要/

export function warningFor(comparison: CanvasComparison | null): string {
  if (!comparison) return '暂无可比较候选，请先查询或重新规划方案。'
  if (comparison.adoptable && comparison.status === 'RECOMMENDED' && !comparison.unavailableReason) {
    return ''
  }
  if (comparison.unavailableReason) return comparison.unavailableReason
  if (comparison.status !== 'RECOMMENDED') {
    const parts: string[] = []
    if (comparison.relaxation?.budgetIncrementDisplay) {
      parts.push(`预算至少增加 ${comparison.relaxation.budgetIncrementDisplay}`)
    }
    if (comparison.relaxation?.timeAdjustmentDisplay) {
      parts.push(`时间条件至少放宽 ${comparison.relaxation.timeAdjustmentDisplay}`)
    }
    if (!parts.length && comparison.relaxation?.suggestions[0]) {
      parts.push(comparison.relaxation.suggestions[0].message)
    }
    if (!parts.length && comparison.informationGaps[0]) parts.push(comparison.informationGaps[0])
    if (parts.length) {
      return `当前没有可行推荐方案（${parts.join('；')}），请调整条件后重新规划；暂不可采用。`
    }
    return '当前没有可行推荐方案，请调整条件后重新规划。'
  }
  if (!comparison.options.length) return '暂无可比较候选，请先查询或重新规划方案。'
  return '当前候选均不满足预算、日期、换乘或余票条件，暂不可采用。'
}

export function isFuzzyTimeText(text: string): boolean {
  return FUZZY_TIME_RE.test(text) && !CONCRETE_TIME_RE.test(text)
}

export type CompareTextDeps = {
  canvas: CanvasData
  comparison: CanvasComparison | null
  mismatch: boolean
  blocked: boolean
  warning: string
  rows: ComparisonOption[]
  orderedSegments: CanvasData['segments']
  segmentCount: number
  locks: number[]
  mix: number[]
  current: number[]
  custom: ComboMeasure | null
  setScore: (value: boolean) => void
  clearSelection: () => void
  setMix: (value: number[]) => void
  setLocks: (value: number[]) => void
  clearSubmitError: () => void
  notice: (message: string) => void
  onRetry?: () => void
  adoptOption: (option: ComparisonOption) => void
  adoptCombo: (mix?: number[]) => void
  compose: (nextMix: number[], preferAdopt: boolean) => boolean
}

function segmentLabel(segmentCount: number, index: number): string {
  if (segmentCount === 2) return index === 0 ? '去程' : '返程'
  return `第 ${index + 1} 段`
}

function lockTargetIndex(text: string, segmentCount: number): number | null {
  if (/去程/.test(text)) return 0
  if (/返程|回程|回来/.test(text)) return segmentCount - 1
  const ordinal = text.match(/第\s*([一二三四1234])\s*段/)
  if (!ordinal) return segmentCount === 1 ? 0 : null
  const chinese = ['一', '二', '三', '四'].indexOf(ordinal[1])
  return chinese >= 0 ? chinese : Number(ordinal[1]) - 1
}

export function interpretCompareText(raw: string, deps: CompareTextDeps): boolean {
  const text = raw.trim()
  if (!text) return false
  if (isFuzzyTimeText(text)) {
    deps.notice('请给出具体到站或出发时刻，我再帮你核对。')
    return true
  }
  if (!COMPARE_CUE_RE.test(text)) return false
  if (!deps.comparison) {
    if (/重试|重新查询|重新比较/.test(text)) {
      deps.notice('正在重新获取方案对比结果…')
      deps.onRetry?.()
      return true
    }
    deps.notice('暂无可比较候选，请先查询或重新规划方案。')
    return true
  }
  if (deps.mismatch) {
    deps.notice('方案对比结果与当前行程不一致，请重新对比后再选择。')
    return true
  }
  if (/为什么|评分|打分/.test(text)) {
    deps.setScore(true)
    deps.notice('已展开五项评分依据。')
    return true
  }
  if (/不要选|别选|不采用|不喜欢/.test(text)) {
    deps.notice('已保留原方案，请告诉我想调整的条件。')
    return true
  }
  if (/取消组合/.test(text)) {
    deps.clearSelection()
    deps.clearSubmitError()
    deps.notice('已取消组合。')
    return true
  }
  if (/重试|重新查询|重新比较/.test(text) && deps.blocked) {
    deps.notice('正在重新获取方案对比结果…')
    deps.onRetry?.()
    return true
  }
  if (/锁定|解锁/.test(text)) {
    const index = lockTargetIndex(text, deps.segmentCount)
    if (index === null) {
      deps.notice('请说明锁定去程还是返程。')
      return true
    }
    if (index < 0 || index >= deps.segmentCount) {
      deps.notice(`当前仅有 ${deps.segmentCount} 个行程段。`)
      return true
    }
    const locking = !/解锁/.test(text)
    if (locking && !deps.rows.length) {
      deps.notice('暂无可组合的候选方案。')
      return true
    }
    if (locking && !deps.current.length) deps.setMix(deps.orderedSegments.map(() => 0))
    deps.setLocks(
      locking
        ? [...new Set([...deps.locks, index])].sort((a, b) => a - b)
        : deps.locks.filter(item => item !== index),
    )
    deps.notice(locking
      ? `已锁定${segmentLabel(deps.segmentCount, index)}。`
      : `已解锁${segmentLabel(deps.segmentCount, index)}。`)
    return true
  }
  if (/采用组合|选组合|选用组合|使用组合|就用组合/.test(text)) {
    if (deps.blocked) {
      deps.notice(
        deps.warning || deps.comparison.unavailableReason || '当前方案对比结果暂不可采用。',
      )
      return true
    }
    if (!deps.current.length || !deps.custom) {
      deps.notice('请先指定要组合的行程段。')
      return true
    }
    if (deps.custom.problem) {
      deps.notice(deps.custom.problem)
      return true
    }
    deps.adoptCombo()
    return true
  }
  const parsed = parseSelectionText(text, deps.comparison, deps.segmentCount)
  if (!parsed) return false
  if (parsed.kind === 'ambiguous') {
    deps.notice(parsed.message)
    return true
  }
  if (deps.blocked) {
    deps.notice(
      deps.warning || deps.comparison.unavailableReason || '当前方案对比结果暂不可采用。',
    )
    return true
  }
  if (parsed.kind === 'combo') {
    const next = deps.orderedSegments.map((_, index) => {
      if (index === 0) return parsed.outbound
      if (index === deps.segmentCount - 1) return parsed.ret
      return 0
    })
    return deps.compose(next, /采用|就要|就用/.test(text))
  }
  if (!ADOPT_CUE_RE.test(text)) {
    const option = deps.rows[parsed.index]
    const total = option?.totalPriceFen === null || option?.totalPriceFen === undefined
      ? '待核实' : formatYuan(option.totalPriceFen)
    deps.notice(`第${['一', '二', '三'][parsed.index] ?? parsed.index + 1}套合计 ${total}。`)
    return true
  }
  const option = deps.rows[parsed.index]
  if (!option) {
    deps.notice(`当前仅有 ${deps.rows.length} 套，请按画布中的编号选择。`)
    return true
  }
  if (!option.adoptable) {
    deps.notice(option.unavailableReason || '该方案当前不可采用。')
    return true
  }
  if (deps.locks.some(index => deps.current.length > 0 && deps.current[index] !== parsed.index)) {
    deps.notice('需要替换的行程段已锁定，请先解锁。')
    return true
  }
  deps.adoptOption(option)
  return true
}

export function combinationNotice(
  canvas: CanvasData,
  comparison: CanvasComparison,
  mix: number[],
): string {
  const measured = measureCombination(canvas, comparison, mix)
  if (!measured) return '请先指定要组合的行程段。'
  if (measured.problem) return measured.problem
  const total = measured.totalFen === null ? '待核实' : formatYuan(measured.totalFen)
  return `已组合，合计 ${total}，用时 ${durationMinutes(measured.minutes)}。`
}
