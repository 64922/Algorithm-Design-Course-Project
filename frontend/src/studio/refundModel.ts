// 正式订单中心退票交互纯逻辑：可选票、分组、试算可提交性与确认门控。
import type {OrderDetail, OrderTicket} from '../services/orders'
import {hasUnknownRefundFee, isConfirmRefundText} from '../services/refunds'
import type {PendingRefund, RefundEstimate} from '../services/refundProtocol'
import {formatYuan} from '../services/canvas'

export type RefundTicketGroup = {
  key: string
  passengerName: string
  segmentPosition: number
  legPositions: number[]
  tickets: OrderTicket[]
  selectableIds: string[]
}

export function selectableRefundTickets(detail: OrderDetail): OrderTicket[] {
  return detail.tickets
    .filter(ticket => ticket.status === 'ISSUED')
    .sort((a, b) =>
      a.segmentPosition - b.segmentPosition
      || a.legPosition - b.legPosition
      || a.passengerPosition - b.passengerPosition)
}

export function refundTicketGroups(detail: OrderDetail): RefundTicketGroup[] {
  const groups = new Map<string, RefundTicketGroup>()
  for (const ticket of selectableRefundTickets(detail)) {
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

export function toggleTicketSelection(current: string[], ticketId: string): string[] {
  return current.includes(ticketId)
    ? current.filter(item => item !== ticketId)
    : [...current, ticketId]
}

export function selectedRefundTickets(detail: OrderDetail, selectedIds: string[]): OrderTicket[] {
  const selected = new Set(selectedIds)
  return selectableRefundTickets(detail).filter(ticket => selected.has(ticket.ticketId))
}

export function estimateCanSubmit(estimate: RefundEstimate | null): boolean {
  return estimate !== null && !hasUnknownRefundFee(estimate) && estimate.impact !== null
}

export function estimateFeeText(feeFen: number | null): string {
  return feeFen === null ? '待核实' : formatYuan(feeFen)
}

export function refundAmountText(amountFen: number | null): string {
  return amountFen === null ? '待核实' : formatYuan(amountFen)
}

export function ticketSummaryLine(ticket: OrderTicket): string {
  return `${ticket.passengerName} · ${ticket.trainNumber} · ${ticket.originStation.name} → `
    + `${ticket.destinationStation.name} · 第${ticket.segmentPosition}段/区间${ticket.legPosition}`
}

export function pendingRefundStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case 'PENDING': return '待文字确认'
    case 'SUCCEEDED': return '退票已办理'
    case 'CANCELLED': return '已取消'
    case 'EXPIRED': return '报价已过期，请重新试算'
    case 'INVALIDATED': return '条件已变化，请重新试算'
    case 'FAILED': return '退票办理失败'
    default: return status || '未生成报价'
  }
}

export function confirmGate(
  pending: PendingRefund | null,
  input: string,
  busy: boolean,
): {enabled: boolean; reason: string} {
  if (busy) return {enabled: false, reason: '正在处理中'}
  if (!pending || pending.status !== 'PENDING') {
    return {enabled: false, reason: '当前没有待确认的退票报价'}
  }
  if (!isConfirmRefundText(input)) {
    return {enabled: false, reason: '请输入“确认退票”后发送'}
  }
  return {enabled: true, reason: ''}
}

export function refundSucceeded(pending: PendingRefund | null): boolean {
  return pending !== null && pending.status === 'SUCCEEDED' && pending.confirmed
}

export function sameTicketBatch(
  targets: string[],
  expected: string[],
): boolean {
  if (targets.length !== expected.length) return false
  const set = new Set(targets)
  return set.size === targets.length && expected.every(item => set.has(item))
}

export function estimateImpactSummary(estimate: RefundEstimate): string {
  if (estimate.impact) return estimate.impact.summary
  if (estimate.message) return estimate.message
  return '手续费或退票条件不完整，不报确定金额。'
}

export function estimateBadge(estimate: RefundEstimate): string {
  if (hasUnknownRefundFee(estimate)) return '费率/条件不完整，未报确定金额'
  if (!estimate.impact) return '已试算；退票影响待核实'
  return '仅试算，未提交退票'
}
