import {useEffect, useState} from 'react'
import {ArrowLeftRight} from 'lucide-react'
import {
  cancelChange,
  changeErrorMessage,
  confirmChange,
  estimateChange,
  isConfirmChangeText,
  listChangeCandidates,
  CHANGE_CONFIRM_TEXT,
  submitChangeRequest,
  type ChangeCandidate,
  type ChangeEstimate,
  type ChangeReplacement,
  type PendingChange,
} from '../services/changes'
import type {OrderDetail} from '../services/orders'
import {localClock, localDate} from '../planner/serverTime'
import {
  candidateKey,
  candidateLabel,
  changeAmountText,
  changeEstimateBadge,
  changeEstimateCanSubmit,
  changeImpactSummary,
  changeTicketGroups,
  confirmChangeGate,
  differenceText,
  pendingChangeStatusLabel,
  selectedChangeTickets,
  settlementText,
  toggleChangeTicket,
} from './changeModel'
import {seatTypeLabel} from './ordersModel'
import {formatYuan} from '../services/canvas'

type Props = {
  detail: OrderDetail
  onChanged: () => void | Promise<void>
}

export function ServerOrderChange({detail, onChanged}: Props) {
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [candidates, setCandidates] = useState<ChangeCandidate[] | null>(null)
  const [candidatesLoading, setCandidatesLoading] = useState(false)
  const [candidatesError, setCandidatesError] = useState('')
  const [chosenKey, setChosenKey] = useState('')
  const [estimate, setEstimate] = useState<ChangeEstimate | null>(null)
  const [pending, setPending] = useState<PendingChange | null>(null)
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const [busy, setBusy] = useState<'' | 'estimate' | 'prepare' | 'confirm' | 'cancel'>('')
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const groups = changeTicketGroups(detail)
  const hasPending = pending?.status === 'PENDING'
  const locked = busy !== '' || hasPending
  const selected = selectedChangeTickets(detail, selectedIds)
  const gate = confirmChangeGate(pending, confirmText, busy !== '')
  const chosen = candidates?.find(item => candidateKey(item) === chosenKey) ?? null

  useEffect(() => {
    if (!selectedIds.length) {
      setCandidates(null)
      setCandidatesError('')
      setCandidatesLoading(false)
      return
    }
    let cancelled = false
    setCandidatesLoading(true)
    setCandidatesError('')
    setCandidates(null)
    setChosenKey('')
    setEstimate(null)
    void listChangeCandidates(detail.orderId, selectedIds[0])
      .then(result => {
        if (cancelled) return
        setCandidates(result.items)
      })
      .catch(caught => {
        if (cancelled) return
        setCandidatesError(changeErrorMessage(caught, '加载改签候选车次失败，请稍后重试'))
      })
      .finally(() => {
        if (!cancelled) setCandidatesLoading(false)
      })
    return () => { cancelled = true }
  }, [detail.orderId, selectedIds.join('|')])

  function changeSelection(next: string[]) {
    setSelectedIds(next)
    setChosenKey('')
    setEstimate(null)
    setPending(null)
    setConversationId(null)
    setConfirmText('')
    setError('')
    setFeedback('')
  }

  function replacements(): ChangeReplacement[] | null {
    if (!chosen || !selectedIds.length) return null
    return selectedIds.map(ticketId => ({
      ticketId,
      candidateId: chosen.candidateId,
      seatType: chosen.seatType,
    }))
  }

  async function runEstimate() {
    const items = replacements()
    if (!items || locked) return
    setBusy('estimate')
    setError('')
    setFeedback('')
    try {
      const result = await estimateChange(detail.orderId, items)
      setEstimate(result)
      setFeedback(changeEstimateCanSubmit(result)
        ? '已按后端已核验规则试算，尚未生成待确认改签；请核对原票、新票、手续费与应补或应退差额。'
        : '费率、条件或替代车次不完整，未报确定金额，暂不能提交改签。')
    } catch (caught) {
      setEstimate(null)
      setError(changeErrorMessage(caught, '改签试算失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  async function runPrepare() {
    const items = replacements()
    if (!items || !estimate || !changeEstimateCanSubmit(estimate) || locked) return
    setBusy('prepare')
    setError('')
    try {
      const result = await submitChangeRequest(
        {orderId: detail.orderId, orderNumber: detail.orderNumber},
        items,
      )
      if (!result.pending) {
        setError('未能生成改签待确认报价，请稍后重试')
        return
      }
      setPending(result.pending)
      setConversationId(result.conversationId)
      setConfirmText('')
      setFeedback(
        `已生成待确认改签报价（${result.pending.ticketCount ?? selectedIds.length} 张票）。`
        + `请在下方输入“${CHANGE_CONFIRM_TEXT}”并发送，确认后才由后端确认处理器办理；其他票不受影响。`,
      )
    } catch (caught) {
      setError(changeErrorMessage(caught, '生成改签待确认报价失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  async function runConfirm() {
    if (!conversationId || !gate.enabled) return
    setBusy('confirm')
    setError('')
    try {
      const result = await confirmChange(conversationId, confirmText)
      const nextPending = result.pending
      if (nextPending?.status === 'SUCCEEDED' && nextPending.confirmed) {
        setPending(null)
        setConversationId(null)
        setEstimate(null)
        setSelectedIds([])
        setChosenKey('')
        setConfirmText('')
        setFeedback('改签已办理，已刷新订单状态与操作记录；原票转为已改签并生成关联新票，其他票保持不变。')
        await onChanged()
      } else {
        const label = pendingChangeStatusLabel(nextPending?.status)
        setPending(null)
        setConversationId(null)
        setEstimate(null)
        setConfirmText('')
        setFeedback(
          `改签未办理：${label}${result.reply ? `。${result.reply}` : '。请重新试算并明确确认。'}`,
        )
        await onChanged()
      }
    } catch (caught) {
      setError(changeErrorMessage(caught, '改签确认失败，请稍后核对订单状态'))
    } finally {
      setBusy('')
    }
  }

  async function runCancel() {
    if (!conversationId || !hasPending || busy) return
    setBusy('cancel')
    setError('')
    try {
      const result = await cancelChange(conversationId)
      setPending(null)
      setConversationId(null)
      setEstimate(null)
      setConfirmText('')
      setFeedback(result.reply || '已取消当前待确认改签操作，票据与库存未变。')
      await onChanged()
    } catch (caught) {
      setError(changeErrorMessage(caught, '取消改签待办失败，请稍后重试'))
    } finally {
      setBusy('')
    }
  }

  return <section className="sxBox sxChangeBox">
    <h3><ArrowLeftRight/>模拟改签 <small>仅对所选已出票票据办理，须指定确切替代车次，其他票保持不变</small></h3>
    {!groups.length
      ? <p>当前没有可改签的已出票票据；已改签生成的车票不可再次改签。</p>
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
                aria-label={`选择改签 ${ticket.passengerName} 第${ticket.segmentPosition}段 区间${ticket.legPosition}`}
                checked={selectedIds.includes(ticket.ticketId)}
                onChange={() => changeSelection(toggleChangeTicket(selectedIds, ticket.ticketId))}/>
              <span>{ticket.passengerName} · {ticket.trainNumber} · {ticket.originStation.name} → {ticket.destinationStation.name} · {seatTypeLabel(ticket.seatType)} · {formatYuan(ticket.priceFen)}</span>
            </label>)}
          </div>
        })}
        <div className="sxLine sxRefundActions">
          <span><small>已选 {selected.length} 张票；替代车次按首张所选票区间列出，所选各票须为同一区间；先只读试算，再生成待确认改签报价，最后由文字确认办理。</small></span>
          <button type="button" disabled={!selectedIds.length || locked}
            onClick={() => void runEstimate()}>
            {busy === 'estimate' ? '试算中…' : '试算改签差额'}
          </button>
        </div>
        {selectedIds.length > 0 && <div className="sxLine sxRefundActions">
          <label>
            <span>选择替代车次：</span>
            <select aria-label="选择替代车次" disabled={locked || candidatesLoading || !candidates}
              value={chosenKey}
              onChange={event => { setChosenKey(event.target.value); setEstimate(null); setError('') }}>
              <option value="">请选择确切替代车次与席别</option>
              {(candidates ?? []).map(candidate => {
                const key = candidateKey(candidate)
                return <option key={key} value={key}>{candidateLabel(candidate)}</option>
              })}
            </select>
          </label>
          {candidatesLoading && <small role="status">正在加载替代车次…</small>}
          {candidatesError && <span role="alert">{candidatesError}</span>}
          {candidates && !candidates.length && <small role="status">该区间暂无可改签的本地模拟替代车次。</small>}
        </div>}
      </>}
    {estimate && <div className="sxQuote" aria-label="改签试算结果">
      <b>{changeEstimateBadge(estimate)}</b>
      <small>规则版本：{estimate.feeRuleVersion ?? '未核验/不可用'}
        {estimate.feeRuleSource ? ` · ${estimate.feeRuleSource}` : ''}</small>
      {estimate.items.map(item => <p key={item.ticketId}>
        原票：{item.passengerName ?? '乘车人'} · {item.trainNumber ?? '车次'} · 第{item.segmentPosition ?? '-'}段/区间{item.legPosition ?? '-'} ·
        {item.seatType ? seatTypeLabel(item.seatType) : '席别未知'} · {item.departureAt ? `${localDate(item.departureAt)} ${localClock(item.departureAt)}` : '时间未知'} · {changeAmountText(item.priceFen)}
        <br/>新票：{item.newTrainNumber ?? '车次未知'} · {item.newSeatType ? seatTypeLabel(item.newSeatType) : '席别未知'} ·
        {item.newDepartureAt ? `${localDate(item.newDepartureAt)} ${localClock(item.newDepartureAt)}` : '时间未知'} · {changeAmountText(item.newPriceFen)}
        <br/>手续费 {changeAmountText(item.feeFen)} · {differenceText(item.priceDifferenceFen)} · 结算 {settlementText(item.settlementFen)}
        {item.reasonCode ? ` · ${item.message ?? item.reasonCode}` : ''}
      </p>)}
      {estimate.changeSegments.map(segment => <p key={`seg-${segment.segmentPosition}`}>{segment.summary}</p>)}
      <p><b>手续费合计 {changeAmountText(estimate.totalFeeFen)} · 价差 {differenceText(estimate.totalPriceDifferenceFen)} · 结算 {settlementText(estimate.totalSettlementFen)}</b></p>
      <p>{estimate.reasonCode && !estimate.changeImpact
        ? estimate.message ?? estimate.reasonCode
        : `影响：${changeImpactSummary(estimate)}`}</p>
      <p>确认方式：生成待确认报价后，需在下方输入“{CHANGE_CONFIRM_TEXT}”并发送；
        后端确认处理器核验旧票、替代车次、规则版本、金额与库存后才将原票转为已改签并生成关联新票，不产生真实支付。</p>
      <div className="sxLine sxRefundActions">
        <button type="button" className="sxBlue" disabled={!changeEstimateCanSubmit(estimate) || locked}
          onClick={() => void runPrepare()}>
          {busy === 'prepare' ? '正在生成待确认报价…' : '提交改签申请'}
        </button>
        {!changeEstimateCanSubmit(estimate)
          && <span role="status">费率、条件或替代车次不完整，暂不能提交改签。</span>}
      </div>
    </div>}
    {pending && hasPending && conversationId && <div className="sxQuote" aria-label="待确认改签报价">
      <b>待确认改签报价 · {pendingChangeStatusLabel(pending.status)}</b>
      <small>订单 {pending.orderNumber ?? detail.orderNumber} · 目标 {pending.ticketCount ?? pending.targets.length} 张票
        {pending.expiresAt
          ? ` · 有效期至 ${localDate(pending.expiresAt)} ${localClock(pending.expiresAt)}`
          : ''}</small>
      <p>手续费 {changeAmountText(pending.feeFen)} · 价差结算 {settlementText(pending.differenceFen)}</p>
      {pending.ruleVersion && <p>规则 {pending.ruleVersion}</p>}
      {pending.impactSummary && <p>{pending.impactSummary}</p>}
      <p>仅当输入“{CHANGE_CONFIRM_TEXT}”并发送后才办理，且只作用于本次报价的同一批目标票；其他票保持不变。</p>
      <div className="sxLine sxRefundActions">
        <input aria-label="确认改签文字" disabled={busy !== ''}
          placeholder={`输入“${CHANGE_CONFIRM_TEXT}”`} value={confirmText}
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
      {isConfirmChangeText(confirmText) && <small>已匹配明确确认文字，可发送确认。</small>}
    </div>}
    {error && <p role="alert">{error}</p>}
    <p aria-live="polite">{feedback}</p>
  </section>
}
