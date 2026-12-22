// 正式订单中心改签交互纯逻辑：可选票、逐票候选选择、费用构成、结算文案与确认门控。
// 暂不与已验收退票模型（refundModel.ts）共用：改签需逐票独立选择替代车次与差额退票费，
// 保持独立演进以避免回归既有退票入口。
import type {OrderDetail, OrderTicket} from '../services/orders'
import type {ChangeReplacement} from '../services/changes'
import {hasUnknownChangeFee, isConfirmChangeText} from '../services/changes'
import type {
  ChangeCandidate,
  ChangeEstimate,
  PendingChange,
} from '../services/changeProtocol'
import {formatYuan} from '../services/canvas'
import {localClock, localDate} from '../planner/serverTime'
import {seatTypeLabel} from './ordersModel'

export type ChangeTicketGroup = {
  key: string
  passengerName: string
  segmentPosition: number
  legPositions: number[]
  tickets: OrderTicket[]
  selectableIds: string[]
}

export function selectableChangeTickets(detail: OrderDetail): OrderTicket[] {
  return detail.tickets
    .filter(ticket => ticket.status === 'ISSUED' && ticket.replacesTicketId === null)
    .sort((a, b) =>
      a.segmentPosition - b.segmentPosition
      || a.legPosition - b.legPosition
      || a.passengerPosition - b.passengerPosition)
}

export function changeTicketGroups(detail: OrderDetail): ChangeTicketGroup[] {
  const groups = new Map<string, ChangeTicketGroup>()
  for (const ticket of selectableChangeTickets(detail)) {
    const key = `${ticket.passengerId}:${ticket.segmentPosition}`
    const existing = groups.get(key)
    if (existing) {
      existing.tickets.push(ticket)
      existing.legPositions = [...new Set([...existing.legPositions, ticket.legPosition])]
        .sort((a, b) => a - b)
      existing.selectableIds.push(ticket.ticketId)
      continue
    }
    groups.set(key, {
      key,
      passengerName: ticket.passengerName,
      segmentPosition: ticket.segmentPosition,
      legPositions: [ticket.legPosition],
      tickets: [ticket],
      selectableIds: [ticket.ticketId],
    })
  }
  return [...groups.values()]
}

export function toggleChangeTicket(current: string[], ticketId: string): string[] {
  return current.includes(ticketId)
    ? current.filter(item => item !== ticketId)
    : [...current, ticketId]
}

export function selectedChangeTickets(detail: OrderDetail, selectedIds: string[]): OrderTicket[] {
  const selected = new Set(selectedIds)
  return selectableChangeTickets(detail).filter(ticket => selected.has(ticket.ticketId))
}

export function candidateKey(candidate: ChangeCandidate): string {
  return `${candidate.candidateId}|${candidate.seatType}`
}

export function candidateLabel(candidate: ChangeCandidate): string {
  return `${candidate.trainNumber} · ${seatTypeLabel(candidate.seatType)} · `
    + `${localDate(candidate.departureAt)} ${localClock(candidate.departureAt)}–`
    + `${localClock(candidate.arrivalAt)} · ${formatYuan(candidate.priceFen)} · `
    + `余 ${candidate.remaining}`
}

export function changeAmountText(amountFen: number | null): string {
  return amountFen === null ? '待核实' : formatYuan(amountFen)
}

export function changeFeeBreakdownText(
  changeFeeFen: number | null | undefined,
  differenceRefundFeeFen: number | null | undefined,
): string {
  if (
    changeFeeFen === null
    || changeFeeFen === undefined
    || differenceRefundFeeFen === null
    || differenceRefundFeeFen === undefined
  ) {
    return '改签手续费 待核实 + 差额退票费 待核实'
  }
  return `改签手续费 ${formatYuan(changeFeeFen)} + 差额退票费 ${formatYuan(differenceRefundFeeFen)}`
}

export function differenceFeeRuleText(
  version: string | null | undefined,
  source: string | null | undefined,
): string {
  if (!version) return '差额退票费规则：未使用（无新票低于原票差额或适用免费档）'
  return `差额退票费规则：${version}${source ? ` · ${source}` : ''}`
}

export function buildChangeReplacements(
  selectedIds: string[],
  chosenByTicket: Record<string, string>,
  candidatesByTicket: Record<string, ChangeCandidate[] | undefined>,
): {replacements: ChangeReplacement[] | null; missingTicketIds: string[]} {
  if (!selectedIds.length) return {replacements: null, missingTicketIds: []}
  const replacements: ChangeReplacement[] = []
  const missingTicketIds: string[] = []
  for (const ticketId of selectedIds) {
    const chosenKey = chosenByTicket[ticketId] ?? ''
    const candidates = candidatesByTicket[ticketId] ?? []
    const chosen = candidates.find(item => candidateKey(item) === chosenKey)
    if (!chosenKey || !chosen) {
      missingTicketIds.push(ticketId)
      continue
    }
    replacements.push({
      ticketId,
      candidateId: chosen.candidateId,
      seatType: chosen.seatType,
    })
  }
  if (missingTicketIds.length) return {replacements: null, missingTicketIds}
  return {replacements, missingTicketIds: []}
}

export function settlementText(settlementFen: number | null): string {
  if (settlementFen === null) return '待核实'
  if (settlementFen > 0) return `应补 ${formatYuan(settlementFen)}`
  if (settlementFen < 0) return `应退 ${formatYuan(-settlementFen)}`
  return '无需补退 ¥0.00'
}

export function differenceText(differenceFen: number | null): string {
  if (differenceFen === null) return '待核实'
  if (differenceFen > 0) return `新票高 ${formatYuan(differenceFen)}`
  if (differenceFen < 0) return `新票低 ${formatYuan(-differenceFen)}`
  return '价差 ¥0.00'
}

export function changeEstimateCanSubmit(estimate: ChangeEstimate | null): boolean {
  return estimate !== null
    && !hasUnknownChangeFee(estimate)
    && estimate.changeImpact !== null
    && estimate.reasonCode === null
}

export function changeEstimateBadge(estimate: ChangeEstimate): string {
  if (hasUnknownChangeFee(estimate)) return '费率/条件或替代车次不完整，未报确定金额'
  if (!estimate.changeImpact) return '已试算；改签影响待核实'
  return '仅试算，未提交改签'
}

export function changeImpactSummary(estimate: ChangeEstimate): string {
  if (estimate.changeImpact) return estimate.changeImpact.summary
  if (estimate.message) return estimate.message
  return '改签条件或替代车次不完整，不报确定金额。'
}

export function pendingChangeStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case 'PENDING': return '待文字确认'
    case 'SUCCEEDED': return '改签已办理'
    case 'CANCELLED': return '已取消'
    case 'EXPIRED': return '报价已过期，请重新试算'
    case 'INVALIDATED': return '条件已变化，请重新试算'
    case 'FAILED': return '改签办理失败'
    default: return status || '未生成报价'
  }
}

export function confirmChangeGate(
  pending: PendingChange | null,
  input: string,
  busy: boolean,
): {enabled: boolean; reason: string} {
  if (busy) return {enabled: false, reason: '正在处理中'}
  if (!pending || pending.status !== 'PENDING') {
    return {enabled: false, reason: '当前没有待确认的改签报价'}
  }
  if (!isConfirmChangeText(input)) {
    return {enabled: false, reason: '请输入“确认改签”后发送'}
  }
  return {enabled: true, reason: ''}
}

export function changeSucceeded(pending: PendingChange | null): boolean {
  return pending !== null && pending.status === 'SUCCEEDED' && pending.confirmed
}
