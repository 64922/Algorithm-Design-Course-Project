// 正式改签服务：只读候选/试算 REST + 会话标准路径（准备/确认/取消），无直接写交易接口。
// 暂不与已验收退票服务（refunds.ts）共用编排层：改签包含逐票替代与差额退票费，
// 独立演进可避免改动回归既有退票入口；仅复用稳定的通用请求/票据批次辅助。
import {
  ApiError,
  createConversation,
  getConversationMessages,
  newClientMessageId,
  postConversationMessage,
  requestApi,
  type FetchLike,
} from './conversations'
import {
  CHANGE_CONFIRM_TEXT,
  parseChangeCandidateList,
  parseChangeEstimate,
  parseConversationPendingChange,
  type ChangeCandidateList,
  type ChangeEstimate,
  type ChangeRunResult,
  type PendingChange,
} from './changeProtocol'
import {sameTicketBatch} from './refundProtocol'
import {waitForRunCompletion} from './refunds'

export {
  CHANGE_CONFIRM_TEXT,
  parseChangeCandidateList,
  parseChangeEstimate,
  parseConversationPendingChange,
} from './changeProtocol'
export {sameTicketBatch} from './refundProtocol'
export type {
  ChangeCandidate,
  ChangeCandidateList,
  ChangeEstimate,
  ChangeFeeItem,
  ChangeImpact,
  ChangeRestoration,
  ChangeRunResult,
  ChangeSegment,
  PendingChange,
} from './changeProtocol'

export type ChangeReplacement = {
  ticketId: string
  candidateId: string
  seatType: string
}

export async function listChangeCandidates(
  orderId: string,
  ticketId: string,
  fetchImpl?: FetchLike,
): Promise<ChangeCandidateList> {
  const data = await requestApi<unknown>(
    `/orders/${encodeURIComponent(orderId)}/change-candidates`
      + `?ticket_id=${encodeURIComponent(ticketId)}`,
    {},
    fetchImpl,
  )
  return parseChangeCandidateList(data)
}

export async function estimateChange(
  orderId: string,
  replacements: ChangeReplacement[],
  fetchImpl?: FetchLike,
): Promise<ChangeEstimate> {
  if (!replacements.length) {
    throw new ApiError('请选择至少一张已出票的待改签车票', 0, 'INVALID_REQUEST', false)
  }
  const ticketIds = replacements.map(item => item.ticketId)
  if (new Set(ticketIds).size !== ticketIds.length) {
    throw new ApiError('改签目标票不能重复', 0, 'INVALID_REQUEST', false)
  }
  const data = await requestApi<unknown>(
    `/orders/${encodeURIComponent(orderId)}/change-estimate`,
    {
      method: 'POST',
      body: {
        ticket_ids: ticketIds,
        replacements: replacements.map(item => ({
          ticket_id: item.ticketId,
          candidate_id: item.candidateId,
          seat_type: item.seatType,
        })),
      },
    },
    fetchImpl,
  )
  return parseChangeEstimate(data)
}

export function buildChangePrepareMessage(
  orderNumber: string,
  replacements: ChangeReplacement[],
): string {
  const pairs = replacements.map(item =>
    `车票 ${item.ticketId} 替代 ${item.candidateId} 席别 ${item.seatType}`,
  )
  return `申请改签 订单号 ${orderNumber} ${pairs.join(' ')}`
}

export function isConfirmChangeText(value: string): boolean {
  return value.trim() === CHANGE_CONFIRM_TEXT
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
): Promise<PendingChange | null> {
  const detail = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(conversationId)}`,
    {},
    fetchImpl,
  )
  return parseConversationPendingChange(detail, conversationId)
}

async function submitAndWait(
  conversationId: string,
  content: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<{runStatus: string; pending: PendingChange | null; reply: string}> {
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

export async function submitChangeRequest(
  order: {orderId: string; orderNumber: string},
  replacements: ChangeReplacement[],
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<ChangeRunResult> {
  const uniqueIds = [...new Set(replacements.map(item => item.ticketId))]
  if (!uniqueIds.length) {
    throw new ApiError('请选择至少一张已出票的待改签车票', 0, 'INVALID_REQUEST', false)
  }
  if (uniqueIds.length !== replacements.length) {
    throw new ApiError('改签目标票不能重复', 0, 'INVALID_REQUEST', false)
  }
  if (new Set(replacements.map(item =>
    `${item.ticketId}|${item.candidateId}|${item.seatType}`,
  )).size !== replacements.length) {
    throw new ApiError('逐票替代对象不能重复', 0, 'INVALID_REQUEST', false)
  }
  const conversation = await createConversation(
    `订单改签 ${order.orderNumber}`,
    fetchImpl,
  )
  const content = buildChangePrepareMessage(order.orderNumber, replacements)
  const outcome = await submitAndWait(conversation.id, content, fetchImpl, wait)
  if (outcome.runStatus !== 'COMPLETED') {
    throw new ApiError(
      outcome.reply || '改签报价请求未完成，请稍后重试',
      0,
      'CHANGE_RUN_INCOMPLETE',
      true,
    )
  }
  const pending = outcome.pending
  const sameTargets = pending !== null && sameTicketBatch(pending.targets, uniqueIds)
  if (!pending || pending.status !== 'PENDING' || !sameTargets) {
    throw new ApiError(
      outcome.reply || '未能生成改签待确认报价，请核对票据与替代车次后重试',
      0,
      'CHANGE_NOT_READY',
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

export async function confirmChange(
  conversationId: string,
  confirmationText: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<ChangeRunResult> {
  if (!isConfirmChangeText(confirmationText)) {
    throw new ApiError(
      `请输入“${CHANGE_CONFIRM_TEXT}”以明确确认本次改签`,
      0,
      'CONFIRM_TEXT_REQUIRED',
      false,
    )
  }
  const outcome = await submitAndWait(
    conversationId,
    CHANGE_CONFIRM_TEXT,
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

export async function cancelChange(
  conversationId: string,
  fetchImpl?: FetchLike,
  wait?: (ms: number) => Promise<void>,
): Promise<ChangeRunResult> {
  const outcome = await submitAndWait(conversationId, '取消', fetchImpl, wait)
  return {
    conversationId,
    runStatus: outcome.runStatus,
    pending: outcome.pending,
    reply: outcome.reply,
  }
}

export function changeErrorMessage(error: unknown, fallback = '改签操作失败，请稍后重试'): string {
  if (error instanceof Error && error.message) return error.message
  return fallback
}

export function hasUnknownChangeFee(estimate: ChangeEstimate): boolean {
  return estimate.totalFeeFen === null
    || estimate.totalChangeFeeFen === null
    || estimate.totalDifferenceRefundFeeFen === null
    || estimate.totalPriceDifferenceFen === null
    || estimate.totalSettlementFen === null
    || estimate.changeImpact === null
    || estimate.items.some(item =>
      item.feeFen === null
      || item.changeFeeFen === null
      || item.differenceRefundFeeFen === null
      || item.newPriceFen === null
      || item.priceDifferenceFen === null
      || item.settlementFen === null,
    )
}


