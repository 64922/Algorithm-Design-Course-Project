// 正式退票服务：只读试算 REST + 会话标准路径（准备/确认/取消），不提供直接写交易接口。
import {
  ApiError,
  createConversation,
  getConversationMessages,
  newClientMessageId,
  postConversationMessage,
  requestApi,
  type FetchLike,
} from './conversations'
import {getRun} from './runs'
import {
  parseConversationPendingRefund,
  parseRefundEstimate,
  REFUND_CONFIRM_TEXT,
  type PendingRefund,
  type RefundEstimate,
  type RefundRunResult,
} from './refundProtocol'

export {
  parseConversationPendingRefund,
  parseRefundEstimate,
  REFUND_CONFIRM_TEXT,
  type PendingRefund,
  type RefundEstimate,
  type RefundFeeItem,
  type RefundImpact,
  type RefundRestoration,
  type RefundRunResult,
  type RefundSegment,
} from './refundProtocol'

export async function estimateRefund(
  orderId: string,
  ticketIds: string[],
  fetchImpl?: FetchLike,
): Promise<RefundEstimate> {
  const data = await requestApi<unknown>(
    `/orders/${encodeURIComponent(orderId)}/refund-estimate`,
    {method: 'POST', body: {ticket_ids: ticketIds}},
    fetchImpl,
  )
  return parseRefundEstimate(data)
}

export function buildRefundPrepareMessage(orderNumber: string, ticketIds: string[]): string {
  return `申请退票 订单号 ${orderNumber} 车票 ${ticketIds.join(' ')}`
}

export function isConfirmRefundText(value: string): boolean {
  return value.trim() === REFUND_CONFIRM_TEXT
}

const TERMINAL_RUN_STATUSES = new Set(['COMPLETED', 'FAILED', 'CANCELLED'])

const defaultWait = (ms: number) => new Promise<void>(resolve => {
  setTimeout(resolve, ms)
})

export async function waitForRunCompletion(
  runId: string,
  fetchImpl?: FetchLike,
  wait: (ms: number) => Promise<void> = defaultWait,
): Promise<string> {
  for (let attempt = 0; attempt < 160; attempt += 1) {
    const run = await getRun(runId, fetchImpl)
    if (TERMINAL_RUN_STATUSES.has(run.status)) return run.status
    await wait(120)
  }
  throw new ApiError('等待处理结果超时，请刷新订单核对状态', 0, 'RUN_TIMEOUT', true)
}

async function lastAssistantReply(
  conversationId: string,
  fetchImpl?: FetchLike,
): Promise<string> {
  const messages = await getConversationMessages(conversationId, fetchImpl)
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'assistant' && messages[index].content.trim()) {
      return messages[index].content.trim()
    }
  }
  return ''
}

async function readPending(
  conversationId: string,
  fetchImpl?: FetchLike,
): Promise<PendingRefund | null> {
  const detail = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(conversationId)}`,
    {},
    fetchImpl,
  )
  return parseConversationPendingRefund(detail, conversationId)
}

async function submitAndWait(
  conversationId: string,
  content: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<{
  runStatus: string
  pending: PendingRefund | null
  reply: string
}> {
  const submission = await postConversationMessage(
    conversationId,
    {clientMessageId: newClientMessageId(), content, source: 'text'},
    fetchImpl,
  )
  const runStatus = await waitForRunCompletion(submission.runId, fetchImpl, wait)
  const pending = await readPending(conversationId, fetchImpl)
  const reply = await lastAssistantReply(conversationId, fetchImpl)
  return {runStatus, pending, reply}
}

export async function submitRefundRequest(
  order: {orderId: string; orderNumber: string},
  ticketIds: string[],
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<RefundRunResult> {
  const uniqueIds = [...new Set(ticketIds)]
  if (!uniqueIds.length) {
    throw new ApiError('请选择至少一张已出票的待退车票', 0, 'INVALID_REQUEST', false)
  }
  if (uniqueIds.length !== ticketIds.length) {
    throw new ApiError('退票目标票不能重复', 0, 'INVALID_REQUEST', false)
  }
  const conversation = await createConversation(
    `订单退票 ${order.orderNumber}`,
    fetchImpl,
  )
  const content = buildRefundPrepareMessage(order.orderNumber, uniqueIds)
  const outcome = await submitAndWait(conversation.id, content, fetchImpl, wait)
  if (outcome.runStatus !== 'COMPLETED') {
    throw new ApiError(
      outcome.reply || '退票报价请求未完成，请稍后重试',
      0,
      'REFUND_RUN_INCOMPLETE',
      true,
    )
  }
  const pending = outcome.pending
  const sameTargets = pending !== null
    && pending.targets.length === uniqueIds.length
    && new Set(pending.targets).size === uniqueIds.length
    && pending.targets.every(item => uniqueIds.includes(item))
  if (!pending || pending.status !== 'PENDING' || !sameTargets) {
    throw new ApiError(
      outcome.reply || '未能生成退票待确认报价，请核对规则或票据状态后重试',
      0,
      'REFUND_NOT_READY',
      true,
    )
  }
  return {
    conversationId: conversation.id,
    runStatus: outcome.runStatus,
    pending,
    reply: outcome.reply,
  }
}

export async function confirmRefund(
  conversationId: string,
  confirmationText: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<RefundRunResult> {
  if (!isConfirmRefundText(confirmationText)) {
    throw new ApiError(
      `请输入“${REFUND_CONFIRM_TEXT}”以明确确认本次退票`,
      0,
      'CONFIRM_TEXT_REQUIRED',
      false,
    )
  }
  const outcome = await submitAndWait(
    conversationId,
    REFUND_CONFIRM_TEXT,
    fetchImpl,
    wait,
  )
  return {
    conversationId,
    runStatus: outcome.runStatus,
    pending: outcome.pending,
    reply: outcome.reply,
  }
}

export async function cancelRefund(
  conversationId: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<RefundRunResult> {
  const outcome = await submitAndWait(conversationId, '取消', fetchImpl, wait)
  return {
    conversationId,
    runStatus: outcome.runStatus,
    pending: outcome.pending,
    reply: outcome.reply,
  }
}

export function refundErrorMessage(error: unknown, fallback = '退票操作失败，请稍后重试'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}

export function hasUnknownRefundFee(estimate: RefundEstimate): boolean {
  return estimate.totalFeeFen === null
    || estimate.totalRefundFen === null
    || estimate.items.some(item => item.feeFen === null || item.refundAmountFen === null)
}
