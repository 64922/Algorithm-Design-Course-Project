// ?????????CanvasData ?????? canvasProtocol ????REST ??/????????
import {requestApi, type FetchLike} from './conversations'
import {
  arr,
  int,
  obj,
  tryParseCanvasData,
  type CanvasData,
} from './canvasProtocol'

export type {
  CanvasBudget,
  CanvasConflict,
  CanvasData,
  CanvasGap,
  CanvasLeg,
  CanvasLocation,
  CanvasOption,
  CanvasPassenger,
  CanvasSegment,
  CanvasStation,
  CanvasStop,
} from './canvasProtocol'
export type {
  CanvasComparison,
  ComparisonCondition,
  ComparisonDimension,
  ComparisonLeg,
  ComparisonOption,
  ComparisonProfile,
  ComparisonReason,
  ComparisonRelaxation,
  ComparisonScoreBreakdown,
  ComparisonSegment,
  ComparisonStation,
  ComparisonStatus,
  ComparisonSuggestion,
  RecommendationTag,
} from './comparisonProtocol'
export {
  CanvasRevisionGate,
  formatYuan,
  parseCanvasData,
  sourceLabel,
  tryParseCanvasData,
  tryParseCanvasUpdatedPayload,
} from './canvasProtocol'
export type {CanvasAcceptOptions} from './canvasProtocol'

type JsonObject = Record<string, unknown>

export type TripCanvasResponse = {revision: number; canvas: CanvasData | null}

export async function getTrip(
  tripId: string,
  fetchImpl?: FetchLike,
): Promise<TripCanvasResponse> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {},
    fetchImpl,
  )
  const raw = obj(data, '计划')
  const revision = int(raw.revision, 'revision', 1)
  const canvas = tryParseCanvasData(raw.canvas)
  return {revision, canvas}
}

export type CanvasModifyResult = {
  revision: number
  changes: Record<string, unknown>
  affectedSegments: number[]
  canvas: CanvasData | null
}

export async function modifyTrip(
  tripId: string,
  input: {expectedRevision: number; changes: Record<string, unknown>},
  fetchImpl?: FetchLike,
): Promise<CanvasModifyResult> {
  const data = await requestApi<unknown>(
    `/trips/${encodeURIComponent(tripId)}`,
    {
      method: 'PATCH',
      body: {expected_revision: input.expectedRevision, changes: input.changes},
    },
    fetchImpl,
  )
  const raw = obj(data, '计划修改结果')
  return {
    revision: int(raw.revision, 'revision', 1),
    changes: obj(raw.changes, 'changes'),
    affectedSegments: arr(raw.affected_segments, 'affected_segments').map(item =>
      int(item, 'affected_segments', 1),
    ),
    canvas: tryParseCanvasData(raw.canvas),
  }
}

export type ComparisonSelection =
  | {optionId: string}
  | {segmentOptionIds: string[]}

export async function modifyTripSelection(
  tripId: string,
  input: {
    expectedRevision: number
    resultSetId: string
    selection: ComparisonSelection
  },
  fetchImpl?: FetchLike,
): Promise<CanvasModifyResult> {
  const selection = 'optionId' in input.selection
    ? {option_id: input.selection.optionId}
    : {segment_option_ids: input.selection.segmentOptionIds}
  return modifyTrip(
    tripId,
    {
      expectedRevision: input.expectedRevision,
      changes: {selection: {result_set_id: input.resultSetId, ...selection}},
    },
    fetchImpl,
  )
}

export type ConversationCanvasState = {
  canvas: CanvasData | null
  activePlan: {tripId: string; revision: number} | null
}

export async function getConversationCanvas(
  conversationId: string,
  fetchImpl?: FetchLike,
): Promise<ConversationCanvasState> {
  const data = await requestApi<unknown>(
    `/conversations/${encodeURIComponent(conversationId)}`,
    {},
    fetchImpl,
  )
  const raw = obj(data, '会话')
  const state = obj(raw.state, '会话状态')
  const focus = obj(state.focus, '会话状态焦点')
  let activePlan: ConversationCanvasState['activePlan'] = null
  if (typeof focus.active_plan === 'object' && focus.active_plan !== null) {
    const plan = focus.active_plan as JsonObject
    if (
      typeof plan.trip_id === 'string' &&
      typeof plan.revision === 'number' &&
      Number.isInteger(plan.revision) &&
      plan.revision >= 1
    ) {
      activePlan = {tripId: plan.trip_id, revision: plan.revision}
    }
  }
  return {canvas: tryParseCanvasData(focus.last_canvas), activePlan}
}
