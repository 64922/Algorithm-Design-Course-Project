import {describe, expect, it} from 'vitest'
import {ApiError, type FetchLike} from './conversations'
import {createConversationForTrip} from './conversations'
import {
  copyTrip,
  deleteTrip,
  getTripDetail,
  listTrips,
  parseTripList,
  renameTrip,
  saveTrip,
  tripErrorMessage,
  tripErrorKind,
} from './trips'
import {sampleCanvasRaw} from './canvasTestFixtures'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

const itemRaw = {
  id: 'trip-1',
  title: '上海周末行',
  status: 'SAVED',
  trip_type: 'ROUND_TRIP',
  revision: 2,
  created_at: '2026-12-20T02:00:00Z',
  updated_at: '2026-12-20T03:00:00Z',
  origin_city: '武汉',
  destination_city: '武汉',
  cities: ['武汉', '上海', '武汉'],
  departure_date: '2026-12-25',
  end_date: '2026-12-27',
  passenger_count: 2,
  passenger_names: ['本人', '小王'],
  segment_count: 2,
  total_price_fen: 60000,
}

function planRaw(id = 'trip-1', revision = 2, status = 'SAVED') {
  return {
    id,
    title: '上海周末行',
    trip_type: 'ROUND_TRIP',
    status,
    passengers: [{id: 'p1', display_name: '本人', position: 1}],
    segments: [],
    hard_budget: null,
    preferred_budget: null,
    constraints: {direct_only: false},
    revision,
    created_at: '2026-12-20T02:00:00Z',
    updated_at: '2026-12-20T03:00:00Z',
  }
}

describe('正式行程服务协议解析', () => {
  it('严格解析行程列表为 camelCase 并拒绝未知字段与损坏字段', () => {
    const parsed = parseTripList({today: '2026-12-20', items: [itemRaw]})
    expect(parsed.today).toBe('2026-12-20')
    expect(parsed.items[0]).toEqual({
      id: 'trip-1',
      title: '上海周末行',
      status: 'SAVED',
      tripType: 'ROUND_TRIP',
      revision: 2,
      createdAt: '2026-12-20T02:00:00Z',
      updatedAt: '2026-12-20T03:00:00Z',
      originCity: '武汉',
      destinationCity: '武汉',
      cities: ['武汉', '上海', '武汉'],
      departureDate: '2026-12-25',
      endDate: '2026-12-27',
      passengerCount: 2,
      passengerNames: ['本人', '小王'],
      segmentCount: 2,
      totalPriceFen: 60000,
    })
    const bad: unknown[] = [
      null,
      {today: '2026/12/20', items: []},
      {today: '2026-12-20', items: [{...itemRaw, extra: 1}]},
      {today: '2026-12-20', items: [{...itemRaw, status: 'UNKNOWN'}]},
      {today: '2026-12-20', items: [{...itemRaw, total_price_fen: -1}]},
      {today: '2026-12-20', items: [{...itemRaw, segment_count: 0}]},
      {today: '2026-12-20', items: [{...itemRaw, departure_date: '12-25'}]},
      {today: '2026-12-20', items: 'bad'},
    ]
    for (const value of bad) expect(() => parseTripList(value)).toThrow(ApiError)
  })

  it('listTrips 注入 fetchImpl 并编码搜索参数', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      return jsonResponse({today: '2026-12-20', items: [itemRaw]})
    }
    const result = await listTrips('  上海 ', fetchImpl)
    expect(calls[0].input).toBe('/api/trips?q=%E4%B8%8A%E6%B5%B7')
    expect(calls[0].init?.method).toBe('GET')
    expect(result.items[0].title).toBe('上海周末行')
    await listTrips('', fetchImpl)
    expect(calls[1].input).toBe('/api/trips')
  })

  it('getTripDetail 严格校验计划、revision 与画布一致性', async () => {
    const fetchImpl: FetchLike = async () =>
      jsonResponse({plan: planRaw(), revision: 2, canvas: sampleCanvasRaw({plan_id: 'trip-1', revision: 2})})
    const detail = await getTripDetail('trip-1', fetchImpl)
    expect(detail.plan.id).toBe('trip-1')
    expect(detail.revision).toBe(2)
    expect(detail.canvas.revision).toBe(2)
    const mismatch: FetchLike = async () =>
      jsonResponse({plan: planRaw(), revision: 2, canvas: sampleCanvasRaw({plan_id: 'other', revision: 2})})
    await expect(getTripDetail('trip-1', mismatch)).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    })
    const missingCanvas: FetchLike = async () =>
      jsonResponse({plan: planRaw(), revision: 2, canvas: null})
    await expect(getTripDetail('trip-1', missingCanvas)).rejects.toThrow(ApiError)
  })

  it('save/rename/copy/delete 请求体、方法与 409 错误转换', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const mutation = {
      plan: planRaw('trip-1', 3),
      revision: 3,
      changes: {status: 'SAVED'},
      affected_segments: [],
      planning: null,
      canvas: sampleCanvasRaw({plan_id: 'trip-1', revision: 3}),
    }
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      if (init?.method === 'DELETE') return new Response(null, {status: 204})
      if (input.endsWith('/copy')) {
        return jsonResponse({
          plan: planRaw('trip-2', 1, 'DRAFT'),
          revision: 1,
          canvas: sampleCanvasRaw({plan_id: 'trip-2', revision: 1}),
        }, 201)
      }
      return jsonResponse(mutation)
    }
    const saved = await saveTrip('trip-1', 2, '新标题', fetchImpl)
    expect(calls[0].input).toBe('/api/trips/trip-1')
    expect(calls[0].init?.method).toBe('PATCH')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      expected_revision: 2,
      status: 'SAVED',
      title: '新标题',
    })
    expect(saved.revision).toBe(3)
    expect(saved.canvas.revision).toBe(3)
    expect(saved.changes).toEqual({status: 'SAVED'})

    await renameTrip('trip-1', 2, '改名', fetchImpl)
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({
      expected_revision: 2,
      title: '改名',
    })

    const copied = await copyTrip('trip-1', {
      expectedRevision: 2,
      title: '副本',
      conversationId: 'conv-1',
    }, fetchImpl)
    expect(calls[2].input).toBe('/api/trips/trip-1/copy')
    expect(calls[2].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[2].init?.body))).toEqual({
      expected_revision: 2,
      title: '副本',
      conversation_id: 'conv-1',
    })
    expect(copied.plan.id).toBe('trip-2')
    await copyTrip('trip-1', {
      expectedRevision: 2,
      conversationId: 'conv-1',
      restoreOriginal: true,
    }, fetchImpl)
    expect(JSON.parse(String(calls[3].init?.body))).toEqual({
      expected_revision: 2,
      conversation_id: 'conv-1',
      restore_original: true,
    })

    await deleteTrip('trip-1', 4, fetchImpl)
    expect(calls[4].input).toBe('/api/trips/trip-1?expected_revision=4')
    expect(calls[4].init?.method).toBe('DELETE')

    const conflict: FetchLike = async () =>
      jsonResponse({
        error: {
          code: 'REVISION_CONFLICT',
          message: '行程计划版本冲突：期望版本 2，当前最新 revision 为 3',
          retryable: true,
          request_id: 'req-1',
          latest_trip_id: 'trip-1',
          latest_revision: 3,
        },
      }, 409)
    const error = await saveTrip('trip-1', 2, undefined, conflict).catch(caught => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 409,
      code: 'REVISION_CONFLICT',
      latestRevision: 3,
      latestTripId: 'trip-1',
      retryable: true,
    })
    expect(tripErrorKind(error)).toBe('conflict')
    expect(tripErrorMessage(error)).toContain('最新 revision 为 3')
    expect(tripErrorKind(new ApiError('参数不合法', 422, 'VALIDATION_ERROR'))).toBe('validation')
    expect(tripErrorKind(new ApiError('不存在', 404, 'NOT_FOUND'))).toBe('not_found')
  })

  it('createConversationForTrip 发送 trip_id 并解析返回会话', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      return jsonResponse({
        id: 'conv-1',
        title: '上海周末行',
        created_at: '2026-12-20T02:00:00Z',
        updated_at: '2026-12-20T02:00:00Z',
      }, 201)
    }
    const conversation = await createConversationForTrip('trip-1', '上海周末行', fetchImpl)
    expect(calls[0].input).toBe('/api/conversations')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({
      trip_id: 'trip-1',
      title: '上海周末行',
    })
    expect(conversation.id).toBe('conv-1')
  })
})
