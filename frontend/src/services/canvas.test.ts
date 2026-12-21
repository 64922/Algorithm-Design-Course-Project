import {describe, expect, it} from 'vitest'
import {
  CanvasRevisionGate,
  getConversationCanvas,
  getTrip,
  modifyTrip,
  parseCanvasData,
  tryParseCanvasUpdatedPayload,
} from './canvas'
import {
  buildCanvasChanges,
  draftFromCanvas,
  estimateCanvasDraft,
  validateCanvasDraft,
} from './canvasDraft'
import {ApiError, type FetchLike} from './conversations'
import {parseCanvasSnapshot} from './canvasSnapshot'
import {createActiveRun, handleRunEvent, type FormalRunDeps} from './formalRun'
import type {Turn} from './demo'
import type {RunEvent} from './runs'

export function sampleCanvasRaw(overrides: Record<string, unknown> = {}) {
  return {
    plan_id: '11111111-1111-1111-1111-111111111111',
    revision: 1,
    title: '武汉往返上海',
    trip_type: 'ROUND_TRIP',
    status: 'DRAFT',
    passengers: [
      {id: 'p1', display_name: '本人', position: 1},
      {id: 'p2', display_name: '小王', position: 2},
    ],
    hard_budget: {amount_fen: 200000, scope: 'TRIP_TOTAL', segment_position: null},
    preferred_budget: null,
    constraints: {direct_only: false},
    segments: [
      {
        position: 1,
        origin: {kind: 'CITY', city: '武汉', station_code: null, station_name: null},
        destination: {kind: 'CITY', city: '上海', station_code: null, station_name: null},
        departure_date: '2026-12-25',
        constraints: {departure_date: '2026-12-25'},
        legs: [
          {
            position: 1,
            candidate_id: 'c1',
            train_number: 'G100',
            train_type: 'G',
            origin_station: {station_code: 'WHN', name: '武汉', city: '武汉'},
            destination_station: {station_code: 'AOH', name: '上海虹桥', city: '上海'},
            departure_at: '2026-12-25T01:00:00Z',
            arrival_at: '2026-12-25T05:00:00Z',
            duration_minutes: 240,
            seat_type: 'SECOND_CLASS',
            seat_type_name: '二等座',
            price_fen: 37100,
            availability: 'AVAILABLE',
            remaining: 20,
            source: 'LOCAL_SIMULATED',
            queried_at: '2026-12-20T02:00:00Z',
            stops: null,
          },
        ],
        options: [
          {
            option_id: 'o1',
            total_price_fen: 148400,
            total_travel_minutes: 480,
            transfer_count: 0,
            tags: ['COMPREHENSIVE'],
          },
        ],
        cost_fen: 74200,
      },
    ],
    total_price_fen: 148400,
    per_passenger_fen: 74200,
    total_travel_minutes: 480,
    budget_difference_fen: 51600,
    source: 'LOCAL_SIMULATED',
    queried_at: '2026-12-20T02:00:00Z',
    coverage_note: '已查范围：直达与本地中转站',
    disclaimer: '仅基于已查范围',
    conflicts: [],
    pending: [],
    coverage_gaps: [],
    recommended_option_ids: ['o1'],
    selected_option_id: 'o1',
    result_set_id: 'r1',
    search_scope: {coverage_mode: 'DIRECT_ONLY'},
    ...overrides,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

describe('正式画布严格解析与版本门控', () => {
  it('解析 CanvasData 为 camelCase 并保留缺失字段为 null', () => {
    const canvas = parseCanvasData(sampleCanvasRaw())
    expect(canvas.planId).toBe('11111111-1111-1111-1111-111111111111')
    expect(canvas.passengers[0].displayName).toBe('本人')
    expect(canvas.hardBudget).toEqual({
      amountFen: 200000,
      scope: 'TRIP_TOTAL',
      segmentPosition: null,
    })
    expect(canvas.segments[0].origin.city).toBe('武汉')
    expect(canvas.segments[0].legs[0].trainNumber).toBe('G100')
    expect(canvas.segments[0].legs[0].stops).toBeNull()
    expect(canvas.budgetDifferenceFen).toBe(51600)
    expect(parseCanvasData(sampleCanvasRaw({budget_difference_fen: -1600})).budgetDifferenceFen).toBe(-1600)
    expect(canvas.selectedOptionId).toBe('o1')
  })

  it('拒绝缺失字段、非法枚举与损坏经停/画布更新负载', () => {
    const bad: unknown[] = [
      null,
      {},
      sampleCanvasRaw({revision: 0}),
      sampleCanvasRaw({plan_id: 1}),
      sampleCanvasRaw({unknown_field: 1}),
      sampleCanvasRaw({hard_budget: {amount_fen: 1, scope: 'TRIP_TOTAL', extra: 1}}),
      sampleCanvasRaw({hard_budget: {amount_fen: 1, scope: 'BAD'}}),
      sampleCanvasRaw({
        segments: [
          {
            ...(sampleCanvasRaw().segments as Record<string, unknown>[])[0],
            origin: {kind: 'PLANET', city: '武汉'},
          },
        ],
      }),
      sampleCanvasRaw({
        segments: [
          {
            ...(sampleCanvasRaw().segments as Record<string, unknown>[])[0],
            legs: [{...((sampleCanvasRaw().segments as Record<string, unknown>[])[0].legs as Record<string, unknown>[])[0], stops: [{sequence: 0}]}],
          },
        ],
      }),
    ]
    for (const value of bad) expect(() => parseCanvasData(value)).toThrow()
    expect(tryParseCanvasUpdatedPayload({plan_id: 'p', revision: 1, canvas: sampleCanvasRaw()})).toBeNull()
    expect(
      tryParseCanvasUpdatedPayload({plan_id: 'p', revision: 1, canvas: sampleCanvasRaw({plan_id: 'p'})})?.revision,
    ).toBe(1)
    expect(tryParseCanvasUpdatedPayload({plan_id: 'p', revision: 2, canvas: sampleCanvasRaw({plan_id: 'p'})})).toBeNull()
  })

  it('CanvasRevisionGate 按 plan_id/revision 单调拒绝旧版本并允许新计划', () => {
    const gate = new CanvasRevisionGate()
    const v1 = parseCanvasData(sampleCanvasRaw())
    const v2 = parseCanvasData(sampleCanvasRaw({revision: 2}))
    expect(gate.accept(v1)).toBe(true)
    expect(gate.accept(v1)).toBe(false)
    expect(gate.accept(v2)).toBe(true)
    expect(gate.accept(v1)).toBe(false)
    gate.note(v1)
    expect(gate.maxRevision(v1.planId)).toBe(2)
    const other = parseCanvasData(sampleCanvasRaw({plan_id: '22222222-2222-2222-2222-222222222222'}))
    expect(gate.accept(other)).toBe(true)
    gate.clear()
    expect(gate.accept(v1)).toBe(true)
  })
})

describe('正式画布 REST 与草稿映射', () => {
  it('PATCH 携带 expected_revision；409 保留最新 revision 与 trip id', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      return jsonResponse({
        revision: 2,
        changes: {passenger_count: 3},
        affected_segments: [1],
        canvas: sampleCanvasRaw({revision: 2}),
      })
    }
    const result = await modifyTrip('trip-1', {expectedRevision: 1, changes: {passenger_count: 3}}, fetchImpl)
    expect(calls[0].input).toBe('/api/trips/trip-1')
    expect(calls[0].init?.method).toBe('PATCH')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      expected_revision: 1,
      changes: {passenger_count: 3},
    })
    expect(result.revision).toBe(2)
    expect(result.canvas?.revision).toBe(2)

    const conflict: FetchLike = async () =>
      jsonResponse(
        {
          error: {
            code: 'REVISION_CONFLICT',
            message: '版本冲突，当前最新 revision 为 3',
            retryable: true,
            request_id: 'req-1',
            latest_trip_id: 'trip-1',
            latest_revision: 3,
          },
        },
        409,
      )
    await expect(
      modifyTrip('trip-1', {expectedRevision: 2, changes: {title: 'x'}}, conflict),
    ).rejects.toMatchObject({
      status: 409,
      code: 'REVISION_CONFLICT',
      latestRevision: 3,
      latestTripId: 'trip-1',
      retryable: true,
    } satisfies Partial<ApiError>)
  })

  it('GET /trips 与会话 state.last_canvas 恢复解析，非法画布安全忽略', async () => {
    const fetchImpl: FetchLike = async input => {
      if (input === '/api/trips/trip-1') {
        return jsonResponse({plan: {}, revision: 2, canvas: sampleCanvasRaw({revision: 2})})
      }
      if (input === '/api/conversations/conv-1') {
        return jsonResponse({
          id: 'conv-1',
          state: {
            focus: {
              last_canvas: sampleCanvasRaw({revision: 3}),
              active_plan: {trip_id: '11111111-1111-1111-1111-111111111111', revision: 3},
            },
          },
        })
      }
      return jsonResponse({
        id: 'conv-2',
        state: {focus: {last_canvas: {bad: true}}},
      })
    }
    const detail = await getTrip('trip-1', fetchImpl)
    expect(detail.revision).toBe(2)
    expect(detail.canvas?.revision).toBe(2)
    const state = await getConversationCanvas('conv-1', fetchImpl)
    expect(state.canvas?.revision).toBe(3)
    expect(state.activePlan?.revision).toBe(3)
    const broken = await getConversationCanvas('conv-2', fetchImpl)
    expect(broken.canvas).toBeNull()
    expect(broken.activePlan).toBeNull()
  })

  it('草稿映射 changes、本地暂估超预算差额且校验非法输入', () => {
    const canvas = parseCanvasData(sampleCanvasRaw())
    const draft = draftFromCanvas(canvas)
    expect(validateCanvasDraft(canvas, draft)).toBe('')
    expect(buildCanvasChanges(canvas, draft)).toEqual({})
    const next = {
      ...draft,
      passengerCount: 3,
      dates: ['2026-12-26'],
      seatType: 'FIRST_CLASS',
      budgetYuan: '2500',
    }
    expect(buildCanvasChanges(canvas, next)).toEqual({
      passenger_count: 3,
      seat_type: 'FIRST_CLASS',
      dates: ['2026-12-26'],
      budget: {amount_fen: 250000, scope: 'TRIP_TOTAL'},
    })
    const estimateUpdated = estimateCanvasDraft(canvas, {...draft, passengerCount: 3})
    expect(estimateUpdated.totalFen).toBe(222600)
    expect(estimateUpdated.text).toContain('超出 ¥226')
    const structural = estimateCanvasDraft(canvas, next)
    expect(structural.totalFen).toBeNull()
    expect(structural.text).toContain('暂估')
    expect(validateCanvasDraft(canvas, {...draft, passengerCount: 0})).not.toBe('')
    expect(validateCanvasDraft(canvas, {...draft, budgetYuan: '-1'})).not.toBe('')
    const cleared = buildCanvasChanges(canvas, {...draft, budgetYuan: ''})
    expect(cleared).toEqual({budget: null})
  })

  it('canvasSnapshot 扩展 serverCanvas/serverRevision 且兼容旧快照', () => {
    const serverCanvas = parseCanvasData(sampleCanvasRaw())
    const parsed = parseCanvasSnapshot({
      trip: null,
      serverCanvas: sampleCanvasRaw(),
      serverRevision: 1,
    })
    expect(parsed?.serverCanvas?.revision).toBe(1)
    expect(parsed?.serverRevision).toBe(1)
    expect(parseCanvasSnapshot({trip: null, mode: 1})?.mode).toBe(1)
    expect(parseCanvasSnapshot({serverCanvas: {bad: true}})).toBeNull()
    expect(parseCanvasSnapshot({serverCanvas: null, serverRevision: 0})?.serverCanvas).toBeNull()
    expect(serverCanvas.planId).toBe('11111111-1111-1111-1111-111111111111')
  })
})

describe('canvas.updated 事件处理', () => {
  it('校验负载并应用；非法负载与停止中的执行不应用', () => {
    const applied: number[] = []
    const notices: string[] = []
    const turn: Turn = {q: 'q', a: '', steps: []}
    const state = {
      current: null as ReturnType<typeof createActiveRun> | null,
      turns: [turn],
      step: 0,
    }
    const deps: FormalRunDeps = {
      getCurrent: () => state.current,
      setCurrent: run => {state.current = run},
      setTurns: update => {state.turns = update(state.turns)},
      setStep: () => undefined,
      endRun: () => undefined,
      submitMessage: async () => ({messageId: 'm', runId: 'r', status: 'PENDING'}),
      loadMessages: async () => [],
      applyCanvas: canvas => {applied.push(canvas.revision)},
      notify: message => {notices.push(message)},
      activeKey: () => 1,
    }
    const run = createActiveRun(1, 0)
    run.runId = 'run-1'
    state.current = run
    const event = (sequence: number, payload: Record<string, unknown>, type = 'canvas.updated'): RunEvent => ({
      eventId: `run-1:${sequence}`,
      runId: 'run-1',
      sequence,
      type,
      timestamp: '2026-12-20T03:00:00+00:00',
      payload,
    })
    handleRunEvent(run, event(1, {plan_id: 'bad', revision: 1, canvas: {}}), deps)
    expect(applied).toEqual([])
    expect(notices.length).toBe(1)
    handleRunEvent(
      run,
      event(2, {
        plan_id: '11111111-1111-1111-1111-111111111111',
        revision: 1,
        canvas: sampleCanvasRaw(),
      }),
      deps,
    )
    expect(applied).toEqual([1])
    run.stopping = true
    handleRunEvent(
      run,
      event(3, {
        plan_id: '11111111-1111-1111-1111-111111111111',
        revision: 2,
        canvas: sampleCanvasRaw({revision: 2}),
      }),
      deps,
    )
    expect(applied).toEqual([1])
  })
})
