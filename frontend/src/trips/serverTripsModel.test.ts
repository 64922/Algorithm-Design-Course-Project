import {describe, expect, it} from 'vitest'
import {parseCanvasData} from '../services/canvasProtocol'
import {sampleCanvasRaw} from '../services/canvasTestFixtures'
import type {TripDetail, TripListItem} from '../services/trips'
import {
  bannerTrip,
  budgetInfo,
  buildCompareMetrics,
  compareLine,
  countdownDays,
  emptyCopy,
  filterTrips,
  formatDateRange,
  formatMinutes,
  matchesTripFilter,
  seatLabelOf,
  stayMinutes,
  todayLabel,
  tripBadgeLabel,
  tripBannerLabel,
  tripPhotoCity,
  tripStatus,
} from './serverTripsModel'

function item(overrides: Partial<TripListItem>): TripListItem {
  return {
    id: 'trip-a',
    title: '上海周末行',
    status: 'SAVED',
    tripType: 'ROUND_TRIP',
    revision: 1,
    createdAt: '2026-12-20T02:00:00Z',
    updatedAt: '2026-12-20T02:00:00Z',
    originCity: '武汉',
    destinationCity: '武汉',
    cities: ['武汉', '上海', '武汉'],
    departureDate: '2026-12-25',
    endDate: '2026-12-27',
    passengerCount: 2,
    passengerNames: ['本人', '小王'],
    segmentCount: 2,
    totalPriceFen: 60000,
    ...overrides,
  }
}

const ITEMS: TripListItem[] = [
  item({id: 'future-far', title: '上海周末行', departureDate: '2026-12-25', endDate: '2026-12-27'}),
  item({
    id: 'past',
    title: '长安寻古之旅',
    cities: ['武汉', '西安', '武汉'],
    originCity: '武汉',
    departureDate: '2026-12-10',
    endDate: '2026-12-11',
    segmentCount: 1,
    updatedAt: '2026-12-19T02:00:00Z',
  }),
  item({
    id: 'draft',
    title: '成渝单线',
    status: 'DRAFT',
    cities: ['成都', '重庆'],
    originCity: '成都',
    departureDate: '2026-12-28',
    endDate: '2026-12-28',
    segmentCount: 1,
    updatedAt: '2026-12-21T02:00:00Z',
    totalPriceFen: null,
  }),
  item({
    id: 'future-near',
    title: 'Shanghai Quick',
    cities: ['武汉', '上海'],
    originCity: '武汉',
    departureDate: '2026-12-22',
    endDate: '2026-12-22',
    segmentCount: 1,
    updatedAt: '2026-12-18T02:00:00Z',
  }),
]

const TODAY = '2026-12-20'

describe('正式我的行程视图纯逻辑', () => {
  it('按真实日期与保存状态分类：规划中/待出发/已结束/进行中/今天出发', () => {
    expect(tripStatus(ITEMS[0], TODAY)).toBe(2)
    expect(tripStatus(ITEMS[1], TODAY)).toBe(1)
    expect(tripStatus({...ITEMS[1], ticketState: 'INCOMPLETE'}, TODAY)).toBe(2)
    expect(tripStatus({...ITEMS[1], ticketState: 'COMPLETED' as const}, TODAY)).toBe(3)
    expect(tripStatus({...ITEMS[2], ticketState: 'COMPLETED' as const}, TODAY)).toBe(1)
    expect(tripStatus(ITEMS[2], TODAY)).toBe(1)
    const todayTrip = {status: 'SAVED' as const, departureDate: '2026-12-20', endDate: '2026-12-20'}
    const ongoing = {status: 'SAVED' as const, departureDate: '2026-12-19', endDate: '2026-12-21'}
    expect(tripStatus(todayTrip, TODAY)).toBe(4)
    expect(tripStatus(ongoing, TODAY)).toBe(4)
    expect(tripStatus({...ongoing, ticketState: 'COMPLETED' as const}, TODAY)).toBe(3)
    expect(tripBadgeLabel(todayTrip, TODAY)).toBe('今天出发')
    expect(tripBadgeLabel(ongoing, TODAY)).toBe('进行中')
    expect(tripBannerLabel(ongoing, TODAY)).toBe('进行中')
    expect(tripBannerLabel({status: 'SAVED', departureDate: '2026-12-22', endDate: '2026-12-22'}, TODAY)).toBe('距出发还有 2 天')
    expect(matchesTripFilter(ongoing, TODAY, 2)).toBe(true)
    expect(matchesTripFilter(ongoing, TODAY, 3)).toBe(false)
    expect(countdownDays({departureDate: '2026-12-19'}, TODAY)).toBeNull()
  })

  it('进行中行程展示横幅不显示负倒计时；无近期计划自动收起', () => {
    const ongoing = item({
      id: 'ongoing',
      title: '进行中的武汉行程',
      departureDate: '2026-12-19',
      endDate: '2026-12-21',
    })
    const base = {query: '', filter: 0 as const, sort: 0 as const, today: TODAY}
    const banner = bannerTrip([ongoing, ITEMS[1]], base)
    expect(banner?.item.id).toBe('ongoing')
    expect(banner?.days).toBeNull()
    expect(tripBannerLabel(ongoing, TODAY)).toBe('进行中')
    expect(bannerTrip([ongoing], {...base, filter: 2})?.item.id).toBe('ongoing')
  })

  it('分类计数、名称与城市搜索、出发时间/最近修改排序', () => {
    const base = {query: '', filter: 0 as const, sort: 0 as const, today: TODAY}
    expect(filterTrips(ITEMS, base).map(row => row.id)).toEqual([
      'draft', 'future-far', 'future-near', 'past',
    ])
    expect(filterTrips(ITEMS, {...base, filter: 1}).map(row => row.id)).toEqual(['draft', 'past'])
    expect(filterTrips(ITEMS, {...base, filter: 2}).map(row => row.id)).toEqual([
      'future-far', 'future-near',
    ])
    expect(filterTrips(ITEMS, {...base, filter: 3})).toEqual([])
    const completed = [{...ITEMS[1], ticketState: 'COMPLETED' as const}, ITEMS[0]]
    expect(filterTrips(completed, {...base, filter: 3}).map(row => row.id)).toEqual(['past'])
    expect(filterTrips(ITEMS, {...base, query: ' 上海 '}).map(row => row.id)).toEqual([
      'future-far', 'future-near',
    ])
    expect(filterTrips(ITEMS, {...base, query: '西安'}).map(row => row.id)).toEqual(['past'])
    expect(filterTrips(ITEMS, {...base, query: 'shanghai'}).map(row => row.id)).toEqual([
      'future-near',
    ])
    expect(filterTrips(ITEMS, {...base, sort: 1}).map(row => row.id)).toEqual([
      'draft', 'future-far', 'past', 'future-near',
    ])
  })

  it('最近待出发计划倒计时与无近期计划自动收起', () => {
    const base = {query: '', filter: 0 as const, sort: 0 as const, today: TODAY}
    const banner = bannerTrip(ITEMS, base)
    expect(banner?.item.id).toBe('future-near')
    expect(banner?.days).toBe(2)
    expect(countdownDays({departureDate: '2026-12-25'}, TODAY)).toBe(5)
    expect(countdownDays({departureDate: null}, TODAY)).toBeNull()
    expect(bannerTrip(ITEMS, {...base, query: '上海'})).toBeNull()
    expect(bannerTrip(ITEMS, {...base, sort: 1})).toBeNull()
    expect(bannerTrip(ITEMS, {...base, filter: 3})).toBeNull()
    const noUpcoming = ITEMS.filter(row => row.status === 'DRAFT' || row.departureDate === '2026-12-10')
    expect(bannerTrip(noUpcoming, base)).toBeNull()
  })

  it('日期范围、照片城市、空态文案与时长/停留计算', () => {
    expect(formatDateRange(ITEMS[0])).toBe('2026.12.25 – 12.27')
    expect(formatDateRange(ITEMS[1])).toBe('2026.12.10')
    expect(todayLabel(TODAY)).toBe('2026.12.20')
    expect(tripPhotoCity(ITEMS[0])).toBe('上海')
    expect(tripPhotoCity(item({cities: ['武汉', '南京', '上海'], originCity: '武汉'}))).toBe('南京')
    expect(tripPhotoCity(item({cities: [], originCity: null}))).toBe('')
    expect(emptyCopy(false)).toEqual({
      title: '下一站，想去哪里？',
      body: '与 RailMind 聊聊你的出行计划，保存后就能在这里继续。',
      action: '开始规划',
    })
    expect(emptyCopy(true)).toEqual({
      title: '没有匹配的行程',
      body: '换个城市名，或清除筛选条件。',
      action: '清除筛选',
    })
    expect(formatMinutes(null)).toBe('待核实')
    expect(formatMinutes(45)).toBe('45分')
    expect(formatMinutes(60)).toBe('1小时')
    expect(formatMinutes(90)).toBe('1小时30分')
    expect(stayMinutes('2026-12-25T05:00:00Z', '2026-12-25T07:30:00Z')).toBe(150)
    expect(stayMinutes('2026-12-25T08:00:00Z', '2026-12-25T07:00:00Z')).toBeNull()
  })

  it('并排比较只展示实际费用/耗时/日期/车次，不产生优劣排名', () => {
    const raw = sampleCanvasRaw({
      plan_id: 'trip-1',
      revision: 2,
      total_price_fen: 44400,
      per_passenger_fen: 22200,
      total_travel_minutes: 310,
      segments: [
        {
          ...(sampleCanvasRaw().segments as Record<string, unknown>[])[0],
          position: 1,
          departure_date: '2026-12-25',
          destination: {kind: 'CITY', city: '上海', station_code: null, station_name: null},
          cost_fen: 22200,
        },
        {
          ...(sampleCanvasRaw().segments as Record<string, unknown>[])[0],
          position: 2,
          departure_date: '2026-12-27',
          origin: {kind: 'CITY', city: '上海', station_code: null, station_name: null},
          destination: {kind: 'CITY', city: '武汉', station_code: null, station_name: null},
          legs: [
            {
              ...((sampleCanvasRaw().segments as Record<string, unknown>[])[0].legs as Record<string, unknown>[])[0],
              position: 1,
              train_number: 'G200',
            },
          ],
          cost_fen: 22200,
        },
      ],
    })
    const canvas = parseCanvasData(raw)
    const detail: TripDetail = {
      plan: {
        id: 'trip-1',
        title: '上海周末行',
        status: 'SAVED',
        tripType: 'ROUND_TRIP',
        revision: 2,
        updatedAt: '2026-12-20T03:00:00Z',
        passengers: [
          {id: 'p1', displayName: '本人', position: 1},
          {id: 'p2', displayName: '小王', position: 2},
        ],
      },
      revision: 2,
      canvas,
    }
    const metrics = buildCompareMetrics(detail)
    expect(metrics.totalText).toBe('¥444')
    expect(metrics.perPersonText).toBe('¥222')
    expect(metrics.durationText).toBe('5小时10分')
    expect(metrics.seatLabel).toBe('二等座')
    expect(metrics.passengerCount).toBe(2)
    expect(metrics.segments).toEqual([
      {position: 1, departureDate: '2026-12-25', destinationCity: '上海', trains: ['G100']},
      {position: 2, departureDate: '2026-12-27', destinationCity: '武汉', trains: ['G200']},
    ])
    expect(compareLine(metrics.segments[1])).toBe('12-27　到武汉 · G200')
    expect('rank' in metrics).toBe(false)
    expect(seatLabelOf(canvas)).toBe('二等座')
    expect(budgetInfo(canvas)).toEqual({prefix: '总预算', amountText: '¥2000'})
    const perPerson = parseCanvasData(sampleCanvasRaw({
      hard_budget: {amount_fen: 100000, scope: 'TRIP_PER_PERSON', segment_position: null},
    }))
    expect(budgetInfo(perPerson)).toEqual({prefix: '总预算', amountText: '¥2000'})
    expect(budgetInfo(parseCanvasData(sampleCanvasRaw({hard_budget: null})))).toBeNull()
  })
})
