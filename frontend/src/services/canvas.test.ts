import {describe, expect, it} from 'vitest'
import {
  CanvasRevisionGate,
  getConversationCanvas,
  getTrip,
  modifyTrip,
  modifyTripSelection,
  parseCanvasData,
  sourceLabel,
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
import {sampleCanvasRaw} from './canvasTestFixtures'
import {applyCanvasSnapshotView} from './canvasSnapshotView'
import {createActiveRun, handleRunEvent, type FormalRunDeps} from './formalRun'
import type {Turn} from './demo'
import type {RunEvent} from './runs'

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

  it('CanvasRevisionGate 按 plan_id/revision 单调拒绝旧版本并允许当前合法新计划', () => {
    const gate = new CanvasRevisionGate()
    const v1 = parseCanvasData(sampleCanvasRaw())
    const v2 = parseCanvasData(sampleCanvasRaw({revision: 2}))
    expect(gate.accept(v1)).toBe(true)
    expect(gate.accept(v1)).toBe(false)
    expect(gate.accept(v2)).toBe(true)
    expect(gate.accept(v1)).toBe(false)
    gate.note(v1)
    expect(gate.maxRevision(v1.planId)).toBe(2)
    const other = parseCanvasData(
      sampleCanvasRaw({plan_id: '22222222-2222-2222-2222-222222222222'}),
    )
    // 跨 plan 的迟到事件默认拒绝；当前活跃执行显式允许全新计划才接受。
    expect(gate.accept(other)).toBe(false)
    expect(gate.currentPlan()).toBe(v1.planId)
    expect(gate.accept(other, {allowNewPlan: true})).toBe(true)
    expect(gate.currentPlan()).toBe(other.planId)
    const oldAgain = parseCanvasData(sampleCanvasRaw({revision: 3}))
    expect(gate.accept(oldAgain, {allowNewPlan: true})).toBe(false)
    gate.note(v1, {makeCurrent: true})
    expect(gate.currentPlan()).toBe(v1.planId)
    gate.clear()
    expect(gate.accept(v1)).toBe(true)
  })

  it('在线来源画布解析与中文来源标签', () => {
    const raw = sampleCanvasRaw({
      source: 'ONLINE_JISU',
      disclaimer: 'ONLINE_JISU 在线查询数据，存在时效性，缺失保持未知',
      segments: [
        {
          ...(sampleCanvasRaw().segments as Record<string, unknown>[])[0],
          legs: [
            {
              ...(
                (sampleCanvasRaw().segments as Record<string, unknown>[])[0]
                  .legs as Record<string, unknown>[]
              )[0],
              source: 'ONLINE_JISU',
              stops: [
                {
                  sequence: 1,
                  station_name: '汉口',
                  station_code: 'HKN',
                  day_offset: 0,
                  arrival_at: null,
                  departure_at: '2026-12-25T23:38:00Z',
                },
              ],
            },
          ],
        },
      ],
    })
    const online = parseCanvasData(raw)
    expect(online.source).toBe('ONLINE_JISU')
    expect(online.segments[0].legs[0].source).toBe('ONLINE_JISU')
    expect(online.segments[0].legs[0].stops?.[0].stationName).toBe('汉口')
    expect(sourceLabel(online.source)).toBe('在线查询')
    expect(sourceLabel('LOCAL_SIMULATED')).toBe('本地模拟')
    expect(sourceLabel('UNKNOWN_SOURCE')).toBe('UNKNOWN_SOURCE')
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

  it('对比采用通过服务层构造 selection 协议字段', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      return jsonResponse({
        revision: 2,
        changes: {selection: {result_set_id: 'set-1', segment_option_ids: ['opt-1', 'opt-2']}},
        affected_segments: [1, 2],
        canvas: sampleCanvasRaw({revision: 2}),
      })
    }
    const combined = await modifyTripSelection(
      'trip-1',
      {
        expectedRevision: 1,
        resultSetId: 'set-1',
        selection: {segmentOptionIds: ['opt-1', 'opt-2']},
      },
      fetchImpl,
    )
    expect(combined.revision).toBe(2)
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      expected_revision: 1,
      changes: {
        selection: {
          result_set_id: 'set-1',
          segment_option_ids: ['opt-1', 'opt-2'],
        },
      },
    })
    await modifyTripSelection(
      'trip-1',
      {expectedRevision: 2, resultSetId: 'set-2', selection: {optionId: 'opt-3'}},
      fetchImpl,
    )
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({
      expected_revision: 2,
      changes: {selection: {result_set_id: 'set-2', option_id: 'opt-3'}},
    })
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

  it('分支快照恢复只恢复对应版本画布且不降低版本门控', () => {
    const gate = new CanvasRevisionGate()
    const v1 = parseCanvasSnapshot({
      serverCanvas: sampleCanvasRaw({revision: 1}),
      serverRevision: 1,
    })?.serverCanvas
    const v2 = parseCanvasSnapshot({
      serverCanvas: sampleCanvasRaw({revision: 2}),
      serverRevision: 2,
    })?.serverCanvas
    expect(v1?.revision).toBe(1)
    expect(v2?.revision).toBe(2)
    expect(gate.accept(v2!)).toBe(true)
    // 用户切回旧分支版本：只恢复该版本画布视图，不回退已接受最高版本。
    gate.note(v1!, {makeCurrent: true})
    expect(gate.currentPlan()).toBe(v1!.planId)
    expect(gate.maxRevision(v1!.planId)).toBe(2)
    expect(gate.accept(v1!)).toBe(false)
    expect(gate.accept(parseCanvasData(sampleCanvasRaw({revision: 3})))).toBe(true)
  })
})

describe('canvas.updated 事件处理', () => {
  it('校验负载并应用；非法负载、跨 plan 旧事件与停止中的执行不应用', () => {
    const applied: string[] = []
    const notices: string[] = []
    const turn: Turn = {q: 'q', a: '', steps: []}
    const state = {
      current: null as ReturnType<typeof createActiveRun> | null,
      turns: [turn],
      step: 0,
    }
    const gate = new CanvasRevisionGate()
    const deps: FormalRunDeps = {
      getCurrent: () => state.current,
      setCurrent: run => {state.current = run},
      setTurns: update => {state.turns = update(state.turns)},
      setStep: () => undefined,
      endRun: () => undefined,
      submitMessage: async () => ({messageId: 'm', runId: 'r', status: 'PENDING'}),
      loadMessages: async () => [],
      applyCanvas: (canvas, meta) => {
        if (gate.accept(canvas, {allowNewPlan: meta?.allowNewPlan === true})) {
          applied.push(canvas.planId)
        }
      },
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
    expect(applied).toEqual(['11111111-1111-1111-1111-111111111111'])
    // 同一活跃执行产生全新 plan 时接受；之后旧 plan 的迟到高版本事件被拒绝。
    const secondPlan = '22222222-2222-2222-2222-222222222222'
    handleRunEvent(
      run,
      event(3, {
        plan_id: secondPlan,
        revision: 1,
        canvas: sampleCanvasRaw({plan_id: secondPlan}),
      }),
      deps,
    )
    expect(applied).toEqual([
      '11111111-1111-1111-1111-111111111111',
      secondPlan,
    ])
    handleRunEvent(
      run,
      event(4, {
        plan_id: '11111111-1111-1111-1111-111111111111',
        revision: 5,
        canvas: sampleCanvasRaw({revision: 5}),
      }),
      deps,
    )
    expect(applied).toHaveLength(2)
    // 旧执行（非当前 current）事件被拒绝。
    const oldRun = createActiveRun(1, 0)
    oldRun.runId = 'run-old'
    handleRunEvent(
      oldRun,
      event(5, {
        plan_id: '33333333-3333-3333-3333-333333333333',
        revision: 1,
        canvas: sampleCanvasRaw({plan_id: '33333333-3333-3333-3333-333333333333'}),
      }),
      deps,
    )
    expect(applied).toHaveLength(2)
    // 停止后迟到事件被拒绝。
    run.stopping = true
    handleRunEvent(
      run,
      event(6, {
        plan_id: secondPlan,
        revision: 2,
        canvas: sampleCanvasRaw({plan_id: secondPlan, revision: 2}),
      }),
      deps,
    )
    expect(applied).toHaveLength(2)
    // 会话 key 变更后当前 run 的事件也不再应用。
    run.stopping = false
    deps.activeKey = () => 2
    handleRunEvent(
      run,
      event(7, {
        plan_id: secondPlan,
        revision: 2,
        canvas: sampleCanvasRaw({plan_id: secondPlan, revision: 2}),
      }),
      deps,
    )
    expect(applied).toHaveLength(2)
  })
})

describe('??????????', () => {
  it('??????????????????????????', () => {
    const parsed = parseCanvasSnapshot({
      trip: null,
      serverCanvas: sampleCanvasRaw({revision: 4}),
      serverRevision: 4,
    })
    expect(parsed).not.toBeNull()
    const restored: Array<number | null | undefined> = []
    let fetchCalls = 0
    const originalFetch = globalThis.fetch
    globalThis.fetch = (async () => {
      fetchCalls += 1
      throw new Error('??????')
    }) as typeof fetch
    try {
      applyCanvasSnapshotView(parsed!, {
        formal: true,
        onlyNewer: false,
        setTrip: () => undefined,
        setRoute: () => undefined,
        setId: () => undefined,
        setNum: () => undefined,
        setMode: () => undefined,
        notice: () => undefined,
        maxRevision: () => 0,
        restore: canvas => restored.push(canvas?.revision),
      })
    } finally {
      globalThis.fetch = originalFetch
    }
    expect(restored).toEqual([4])
    expect(fetchCalls).toBe(0)
  })
})
