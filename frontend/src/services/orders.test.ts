import {describe, expect, it} from 'vitest'
import {ApiError, type FetchLike} from './conversations'
import {
  getOrderDetail,
  listOrderEvents,
  listOrders,
  orderErrorMessage,
  parseOrderDetail,
  parseOrderEvent,
  parseOrderList,
  parseOrderSummary,
  parseOrderTicket,
} from './orders'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {'Content-Type': 'application/json'},
  })
}

const station = {id: 's1', station_code: 'HKN', name: '汉口', city: '武汉'}
const summaryRaw = {
  order_id: 'o1',
  order_number: 'RM-ABC123',
  status: 'ISSUED',
  created_at: '2026-12-20T02:00:00Z',
  trip_id: 't1',
  title: '武汉 ⇄ 上海',
  route_cities: ['武汉', '上海', '武汉'],
  departure_date: '2026-12-25',
  end_date: '2026-12-26',
  passenger_names: ['本人', '小王'],
  ticket_count: 1,
  total_amount_fen: 37100,
}
const ticketRaw = {
  ticket_id: 'tk1',
  order_id: 'o1',
  passenger_id: 'p1',
  passenger_name: '本人',
  passenger_position: 1,
  status: 'ISSUED',
  price_fen: 37100,
  issued_at: '2026-12-20T02:00:00Z',
  replaces_ticket_id: null,
  trip_id: 't1',
  trip_title: '武汉至上海往返',
  segment_position: 1,
  leg_position: 1,
  candidate_id: 'c1',
  train_number: 'G1022',
  train_type: 'G',
  origin_station: station,
  destination_station: {id: 's2', station_code: 'AOH', name: '上海虹桥', city: '上海'},
  departure_at: '2026-12-25T00:00:00Z',
  arrival_at: '2026-12-25T04:45:00Z',
  duration_minutes: 285,
  seat_type: 'SECOND_CLASS',
  source: 'LOCAL_SIMULATED',
  queried_at: '2026-12-20T02:00:00Z',
}
const eventRaw = {
  event_id: 'e1',
  order_id: 'o1',
  operation_id: 'op1',
  event_type: 'BOOKING_ISSUED',
  ticket_ids: ['tk1'],
  amount_fen: 37100,
  created_at: '2026-12-20T02:00:00Z',
}
const detailRaw = {...summaryRaw, tickets: [ticketRaw], history: [eventRaw]}

describe('正式订单服务协议解析', () => {
  it('严格解析订单摘要/票据/历史并转换为 camelCase', () => {
    const summary = parseOrderSummary(summaryRaw)
    expect(summary.orderId).toBe('o1')
    expect(summary.orderNumber).toBe('RM-ABC123')
    expect(summary.tripId).toBe('t1')
    expect(summary.routeCities).toEqual(['武汉', '上海', '武汉'])
    expect(summary.departureDate).toBe('2026-12-25')
    expect(summary.ticketCount).toBe(1)
    expect(summary.totalAmountFen).toBe(37100)
    expect(parseOrderList({items: [summaryRaw]})[0].title).toBe('武汉 ⇄ 上海')
    const ticket = parseOrderTicket(ticketRaw)
    expect(ticket.ticketId).toBe('tk1')
    expect(ticket.passengerName).toBe('本人')
    expect(ticket.originStation).toEqual({
      id: 's1', stationCode: 'HKN', name: '汉口', city: '武汉',
    })
    expect(ticket.replacesTicketId).toBeNull()
    expect(ticket.seatType).toBe('SECOND_CLASS')
    expect(ticket.source).toBe('LOCAL_SIMULATED')
    const event = parseOrderEvent(eventRaw)
    expect(event.eventType).toBe('BOOKING_ISSUED')
    expect(event.ticketIds).toEqual(['tk1'])
    const detail = parseOrderDetail(detailRaw)
    expect(detail.orderId).toBe('o1')
    expect(detail.tickets[0].trainNumber).toBe('G1022')
    expect(detail.history[0].operationId).toBe('op1')

    for (const bad of [
      null,
      {...summaryRaw, extra: 1},
      {...summaryRaw, status: 'UNKNOWN'},
      {...summaryRaw, total_amount_fen: -1},
      {...summaryRaw, departure_date: '12-25'},
      {...summaryRaw, order_id: undefined},
    ]) {
      expect(() => parseOrderSummary(bad)).toThrow(ApiError)
    }
    expect(() => parseOrderList({items: [summaryRaw], extra: []})).toThrow(ApiError)
    expect(() => parseOrderTicket({...ticketRaw, source: 'UNKNOWN'})).toThrow(ApiError)
    expect(() => parseOrderTicket({...ticketRaw, segment_position: 5})).toThrow(ApiError)
    expect(() => parseOrderTicket({...ticketRaw, origin_station: {...station, extra: 1}}))
      .toThrow(ApiError)
    expect(() => parseOrderDetail({...detailRaw, ticket_count: 2})).toThrow(ApiError)
    expect(() => parseOrderDetail({...detailRaw, tickets: [{...ticketRaw, order_id: 'o2'}]}))
      .toThrow(ApiError)
    const changedOld = {...ticketRaw, ticket_id: 'tk0', status: 'CHANGED'}
    const replacement = {
      ...ticketRaw,
      ticket_id: 'tk1',
      replaces_ticket_id: 'tk0',
    }
    const changedDetail = parseOrderDetail({
      ...detailRaw,
      tickets: [changedOld, replacement],
      ticket_count: 1,
    })
    expect(changedDetail.tickets).toHaveLength(2)
    expect(changedDetail.tickets[0].status).toBe('CHANGED')
    expect(changedDetail.tickets[1].replacesTicketId).toBe('tk0')
    expect(() => parseOrderDetail({
      ...detailRaw,
      tickets: [ticketRaw, {...replacement, ticket_id: 'tk2'}],
    })).toThrow(ApiError)
    expect(() => parseOrderEvent({...eventRaw, amount_fen: -1})).toThrow(ApiError)
  })

  it('listOrders/getOrderDetail/listOrderEvents 注入 fetchImpl 并保留 API 错误', async () => {
    const calls: {input: string; init?: RequestInit}[] = []
    const fetchImpl: FetchLike = async (input, init) => {
      calls.push({input, init})
      if (input.includes('/o-missing')) {
        return jsonResponse({
          error: {
            code: 'NOT_FOUND',
            message: '订单不存在或已被删除',
            retryable: false,
            request_id: 'r1',
          },
        }, 404)
      }
      if (input.endsWith('/events')) return jsonResponse({items: [eventRaw]})
      if (input.includes('/o1')) return jsonResponse(detailRaw)
      return jsonResponse({items: [summaryRaw]})
    }
    const list = await listOrders({
      query: ' 小王 ',
      status: 'ISSUED',
      departureDate: '2026-12-25',
      tripId: 't1',
    }, fetchImpl)
    expect(list).toHaveLength(1)
    expect(calls[0].input).toBe(
      '/api/orders?q=%E5%B0%8F%E7%8E%8B&status=ISSUED&departure_date=2026-12-25&trip_id=t1',
    )
    expect(calls[0].init?.method).toBe('GET')
    await listOrders({}, fetchImpl)
    expect(calls[1].input).toBe('/api/orders')
    const detail = await getOrderDetail('o1', fetchImpl)
    expect(calls[2].input).toBe('/api/orders/o1')
    expect(detail.tickets).toHaveLength(1)
    const events = await listOrderEvents('o1', fetchImpl)
    expect(calls[3].input).toBe('/api/orders/o1/events')
    expect(events[0].eventId).toBe('e1')
    await expect(getOrderDetail('o-missing', fetchImpl)).rejects.toMatchObject({
      status: 404,
      code: 'NOT_FOUND',
      message: '订单不存在或已被删除',
    })
    const serverError: FetchLike = async () => jsonResponse({
      error: {
        code: 'DATA_SOURCE_UNAVAILABLE',
        message: '本地订单数据暂不可用，请稍后重试',
        retryable: true,
        request_id: 'r2',
      },
    }, 503)
    await expect(listOrders({}, serverError)).rejects.toMatchObject({
      status: 503,
      code: 'DATA_SOURCE_UNAVAILABLE',
      retryable: true,
    })
    const validationError: FetchLike = async () => jsonResponse({
      error: {code: 'VALIDATION_ERROR', message: '请求参数不合法', retryable: false, request_id: 'r3'},
    }, 422)
    await expect(listOrders({status: 'ISSUED'}, validationError)).rejects.toMatchObject({
      status: 422,
      code: 'VALIDATION_ERROR',
    })
    expect(orderErrorMessage(new Error('网络中断'), '回退')).toBe('网络中断')
    expect(orderErrorMessage(null, '回退')).toBe('回退')
  })
})
