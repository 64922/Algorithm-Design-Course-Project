import {useState} from 'react'
import {Undo2} from 'lucide-react'
import {formatYuan} from '../services/canvas'
import {
  cancelRefund,
  confirmRefund,
  estimateRefund,
  hasUnknownRefundFee,
  isConfirmRefundText,
  REFUND_CONFIRM_TEXT,
  refundErrorMessage,
  submitRefundRequest,
  type PendingRefund,
  type RefundEstimate,
} from '../services/refunds'
import type {OrderDetail} from '../services/orders'
import {localClock, localDate} from '../planner/serverTime'
import {
  confirmGate,
  estimateBadge,
  estimateCanSubmit,
  estimateFeeText,
  estimateImpactSummary,
  pendingRefundStatusLabel,
  refundAmountText,
  refundSucceeded,
  refundTicketGroups,
  selectedRefundTickets,
  ticketSummaryLine,
  toggleTicketSelection,
} from './refundModel'

type Props = {
  detail: OrderDetail
  onRefunded: () => void | Promise<void>
}

export function ServerOrderRefund({detail, onRefunded}: Props) {
  const groups = refundTicketGroups(detail)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [estimate, setEstimate] = useState<RefundEstimate | null>(null)
  const [pending, setPending] = useState<PendingRefund | null>(null)
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const [busy, setBusy] = useState<'' | 'estimate' | 'prepare' | 'confirm' | 'cancel'>('')
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const hasPending = pending?.status === 'PENDING'
  const locked = busy !== '' || hasPending
  const selected = selectedRefundTickets(detail, selectedIds)
  const gate = confirmGate(pending, confirmText, busy !== '')

  function changeSelection(next: string[]) {
    setSelectedIds(next)
    setEstimate(null)
    setError('')
    setFeedback('')
  }

  async function runEstimate() {
    if (!selectedIds.length || locked) return
    setBusy('estimate')
    setError('')
    setFeedback('')
    try {
      const result = await estimateRefund(detail.orderId, selectedIds)
      setEstimate(result)
      setFeedback(estimateCanSubmit(result)
        ? '已按后端已核验规则试算，尚未生成待确认退票；请核对下方手续费与影响。'
        : '费率或退票条件不完整，未报确定金额，暂不能提交退票。')
    } catch (caught) {
      setEstimate(null)
      setError(refundErrorMessage(caught, '退票试算失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  async function runPrepare() {
    if (!estimate || !selectedIds.length || !estimateCanSubmit(estimate) || locked) return
    setBusy('prepare')
    setError('')
    try {
      const result = await submitRefundRequest(
        {orderId: detail.orderId, orderNumber: detail.orderNumber},
        selectedIds,
      )
      if (!result.pending) {
        setError('未能生成退票待确认报价，请稍后重试')
        return
      }
      setPending(result.pending)
      setConversationId(result.conversationId)
      setConfirmText('')
      setFeedback(
        `已生成待确认退票报价（${result.pending.ticketCount ?? selectedIds.length} 张票）。`
        + `请在下方输入“${REFUND_CONFIRM_TEXT}”并发送，确认后才由后端确认处理器办理；其他票不受影响。`,
      )
    } catch (caught) {
      setError(refundErrorMessage(caught, '生成退票待确认报价失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  async function runConfirm() {
    if (!conversationId || !gate.enabled) return
    setBusy('confirm')
    setError('')
    try {
      const result = await confirmRefund(conversationId, confirmText)
      const nextPending = result.pending
      if (refundSucceeded(nextPending)) {
        setPending(null)
        setConversationId(null)
        setEstimate(null)
        setSelectedIds([])
        setConfirmText('')
        setFeedback('退票已办理，已刷新订单状态与操作记录；其他票保持不变。')
        await onRefunded()
      } else {
        const label = pendingRefundStatusLabel(nextPending?.status)
        setPending(null)
        setConversationId(null)
        setEstimate(null)
        setConfirmText('')
        setFeedback(
          `退票未办理：${label}${result.reply ? `。${result.reply}` : '。请重新试算并明确确认。'}`,
        )
        await onRefunded()
      }
    } catch (caught) {
      setError(refundErrorMessage(caught, '退票确认失败，请稍后核对订单状态'))
    } finally {
      setBusy('')
    }
  }

  async function runCancel() {
    if (!conversationId || !hasPending || busy) return
    setBusy('cancel')
    setError('')
    try {
      const result = await cancelRefund(conversationId)
      setPending(null)
      setConversationId(null)
      setEstimate(null)
      setConfirmText('')
      setFeedback(result.reply || '已取消当前待确认退票操作，票据与库存未变。')
      await onRefunded()
    } catch (caught) {
      setError(refundErrorMessage(caught, '取消退票待办失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  return <section className="sxBox sxRefundBox">
    <h3><Undo2/>模拟退票 <small>仅对所选已出票票据办理，其他票保持不变</small></h3>
    {!groups.length
      ? <p>当前没有可退的已出票票据。改签等后续能力尚未开放。</p>
      : <>
        {groups.map(group => {
          const allSelected = group.selectableIds.every(id => selectedIds.includes(id))
          return <div className="sxRefundGroup" key={group.key}>
            <div className="sxLine">
              <b>{group.passengerName} · 第 {group.segmentPosition} 段（区间 {group.legPositions.join('、')}）</b>
              <button type="button" disabled={locked}
                onClick={() => changeSelection(allSelected
                  ? selectedIds.filter(id => !group.selectableIds.includes(id))
                  : [...new Set([...selectedIds, ...group.selectableIds])])}>
                {allSelected ? '取消本段' : '选择本段'}
              </button>
            </div>
            {group.tickets.map(ticket => <label key={ticket.ticketId}>
              <input type="checkbox" disabled={locked}
                aria-label={`选择退票 ${ticket.passengerName} 第${ticket.segmentPosition}段 区间${ticket.legPosition}`}
                checked={selectedIds.includes(ticket.ticketId)}
                onChange={() => changeSelection(toggleTicketSelection(selectedIds, ticket.ticketId))}/>
              <span>{ticketSummaryLine(ticket)} · {formatYuan(ticket.priceFen)}</span>
            </label>)}
          </div>
        })}
        <div className="sxLine sxRefundActions">
          <span><small>已选 {selected.length} 张票；先只读试算，再生成待确认退票报价，最后由文字确认办理。</small></span>
          <button type="button" disabled={!selectedIds.length || locked}
            onClick={() => void runEstimate()}>
            {busy === 'estimate' ? '试算中…' : '试算退票费'}
          </button>
        </div>
      </>}
    {estimate && <div className="sxQuote" aria-label="退票试算结果">
      <b>{estimateBadge(estimate)}</b>
      <small>规则版本：{estimate.feeRuleVersion ?? '未核验/不可用'}
        {estimate.feeRuleSource ? ` · ${estimate.feeRuleSource}` : ''}</small>
      {estimate.items.map(item => <p key={item.ticketId}>
        {item.passengerName ?? '乘车人'} · {item.trainNumber ?? '车次'} · 第{item.segmentPosition ?? '-'}段/
        区间{item.legPosition ?? '-'} · 票价 {refundAmountText(item.priceFen)} ·
        手续费 {estimateFeeText(item.feeFen)} · 应退 {refundAmountText(item.refundAmountFen)}
        {item.reasonCode ? ` · ${item.message ?? item.reasonCode}` : ''}
      </p>)}
      {estimate.segments.map(segment => <p key={`seg-${segment.segmentPosition}`}>{segment.summary}</p>)}
      <p><b>手续费合计 {estimateFeeText(estimate.totalFeeFen)} · 应退合计 {refundAmountText(estimate.totalRefundFen)}</b></p>
      <p>{estimate.message && hasUnknownRefundFee(estimate)
        ? estimate.message
        : `影响：${estimateImpactSummary(estimate)}`}</p>
      <p>确认方式：生成待确认报价后，需在下方输入“{REFUND_CONFIRM_TEXT}”并发送；
        后端确认处理器核验票据、规则版本与金额后才变更所选票，不产生真实退款。</p>
      <div className="sxLine sxRefundActions">
        <button type="button" className="sxBlue" disabled={!estimateCanSubmit(estimate) || locked}
          onClick={() => void runPrepare()}>
          {busy === 'prepare' ? '正在生成待确认报价…' : '提交退票申请'}
        </button>
        {!estimateCanSubmit(estimate)
          && <span role="status">费率或条件不完整，暂不能提交退票。</span>}
      </div>
    </div>}
    {pending && hasPending && conversationId && <div className="sxQuote" aria-label="待确认退票报价">
      <b>待确认退票报价 · {pendingRefundStatusLabel(pending.status)}</b>
      <small>订单 {pending.orderNumber ?? detail.orderNumber} · 目标 {pending.ticketCount ?? pending.targets.length} 张票
        {pending.expiresAt
          ? ` · 有效期至 ${localDate(pending.expiresAt)} ${localClock(pending.expiresAt)}`
          : ''}</small>
      <p>手续费 {estimateFeeText(pending.feeFen)} · 应退 {refundAmountText(pending.totalAmountFen)}
        {pending.ruleVersion ? ` · 规则 ${pending.ruleVersion}` : ''}</p>
      {pending.impactSummary && <p>{pending.impactSummary}</p>}
      <p>仅当输入“{REFUND_CONFIRM_TEXT}”并发送后才办理，且只作用于本次报价的同一批目标票；其他票保持不变。</p>
      <div className="sxLine sxRefundActions">
        <input aria-label="确认退票文字" disabled={busy !== ''}
          placeholder={`输入“${REFUND_CONFIRM_TEXT}”`} value={confirmText}
          onChange={event => setConfirmText(event.target.value)}/>
        <button type="button" className="sxBlue" disabled={!gate.enabled}
          onClick={() => void runConfirm()}>
          {busy === 'confirm' ? '正在办理…' : '发送确认'}
        </button>
        <button type="button" disabled={busy !== ''} onClick={() => void runCancel()}>
          {busy === 'cancel' ? '正在取消…' : '取消待确认'}
        </button>
      </div>
      {!gate.enabled && !busy && <small role="status">{gate.reason}</small>}
      {isConfirmRefundText(confirmText) && <small>已匹配明确确认文字，可发送确认。</small>}
    </div>}
    {error && <p role="alert">{error}</p>}
    <p aria-live="polite">{feedback}</p>
  </section>
}
