import {sampleCanvasRaw} from './canvasTestFixtures'

const IDS = {
  plan: '11111111-1111-1111-1111-111111111111',
  set: '99999999-9999-9999-9999-999999999999',
  options: [
    'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
    'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
    'cccccccc-cccc-cccc-cccc-cccccccccccc',
  ],
}

function station(code: string, name: string, city: string) {
  return {station_code: code, name, city}
}

function leg(
  position: number,
  candidateId: string,
  trainNumber: string,
  origin: ReturnType<typeof station>,
  destination: ReturnType<typeof station>,
  departureAt: string,
  arrivalAt: string,
  priceFen: number,
  remaining: number | null = 20,
  availability = remaining === null ? 'UNKNOWN' : 'AVAILABLE',
) {
  return {
    position, candidate_id: candidateId, train_number: trainNumber, train_type: 'G',
    origin_station: origin, destination_station: destination,
    departure_at: departureAt, arrival_at: arrivalAt,
    duration_minutes: Math.round((Date.parse(arrivalAt) - Date.parse(departureAt)) / 60000),
    seat_type: 'SECOND_CLASS', seat_type_name: '二等座', price_fen: priceFen,
    availability, remaining, source: 'LOCAL_SIMULATED', queried_at: '2026-12-20T02:00:00Z',
  }
}

const OUT_START = '2026-12-25T01:00:00Z'
const OUT_END = '2026-12-25T05:00:00Z'
const RET_START = '2026-12-26T01:00:00Z'
const RET_END = '2026-12-26T05:00:00Z'

function scoreBreakdowns(optionIndex: number) {
  return ['COMPREHENSIVE', 'ECONOMY', 'TIME', 'COMFORT'].map(profile => ({
    profile,
    total_score: 80 - optionIndex * 5,
    dimensions: [
      ['PRICE', 0.8, 35, 28],
      ['DURATION', 0.7, 30, 21],
      ['TIME_MATCH', 1, 15, 15],
      ['TRANSFER_CONVENIENCE', 1, 15, 15],
      ['TRAIN_SEAT_MATCH', 1, 5, 5],
    ].map(([dimension, utility, weight, points]) => ({
      dimension, utility, weight_percent: weight, weighted_points: points,
      formula: 'f', explanation: 'e', evidence: [],
    })),
    normalization_ranges: [],
  }))
}

export function sampleComparisonOptionRaw(index: number, pricePerLeg: number) {
  const optionId = IDS.options[index]
  return {
    option_id: optionId,
    tags: [['COMPREHENSIVE'], ['CHEAPEST'], ['FASTEST']][index],
    total_price_fen: pricePerLeg * 2 * 2,
    per_passenger_total_fen: pricePerLeg * 2,
    total_travel_minutes: 480 + index * 30,
    transfer_count: 0,
    comprehensive_score: 80 - index * 5,
    profile_score: 80 - index * 5,
    price_difference_fen: index === 0 ? 0 : (pricePerLeg - 33600) * 4,
    duration_difference_minutes: index * 30,
    score_breakdowns: scoreBreakdowns(index),
    reasons: [{code: 'PRIMARY', message: `方案 ${index + 1}`}],
    conditions: [],
    segments: [
      {
        position: 1, origin_city: '武汉', destination_city: '上海', departure_date: '2026-12-25',
        legs: [leg(1, `c-out-${index}`, `G10${index + 1}`, station('WHN', '武汉', '武汉'),
          station('AOH', '上海虹桥', '上海'), OUT_START, OUT_END, pricePerLeg)],
      },
      {
        position: 2, origin_city: '上海', destination_city: '武汉', departure_date: '2026-12-26',
        legs: [leg(1, `c-ret-${index}`, `G20${index + 1}`, station('AOH', '上海虹桥', '上海'),
          station('WHN', '武汉', '武汉'), RET_START, RET_END, pricePerLeg)],
      },
    ],
    adoptable: true,
    unavailable_reason: null,
  }
}

export function sampleComparisonRaw(overrides: Record<string, unknown> = {}) {
  return {
    result_set_id: IDS.set,
    plan_id: IDS.plan,
    revision: 1,
    profile: 'COMPREHENSIVE',
    status: 'RECOMMENDED',
    feasible_count: 3,
    pareto_option_ids: [IDS.options[0], IDS.options[1], IDS.options[2]],
    options: [
      sampleComparisonOptionRaw(0, 33600),
      sampleComparisonOptionRaw(1, 28100),
      sampleComparisonOptionRaw(2, 36900),
    ],
    relaxation: null,
    information_gaps: [],
    notes: ['结果基于已查范围'],
    disclaimer: '仅基于已查范围与本地模拟数据',
    source: 'LOCAL_SIMULATED',
    queried_at: '2026-12-20T02:00:00Z',
    expires_at: '2026-12-20T02:30:00Z',
    adoptable: true,
    unavailable_reason: null,
    ...overrides,
  }
}

function segmentRaw(position: number, origin: [string, string, string], destination: [string, string, string],
  date: string, legRaw: ReturnType<typeof leg>) {
  return {
    position,
    origin: {kind: 'CITY', city: origin[2], station_code: null, station_name: null},
    destination: {kind: 'CITY', city: destination[2], station_code: null, station_name: null},
    departure_date: date,
    constraints: {departure_date: date},
    legs: [legRaw],
    options: [],
    cost_fen: legRaw.price_fen * 2,
  }
}

export type ComparableCanvasRaw = ReturnType<typeof sampleCanvasRaw> & {
  comparison: ReturnType<typeof sampleComparisonRaw> | null | undefined
}

export function sampleComparableCanvasRaw(
  overrides: Record<string, unknown> = {},
): ComparableCanvasRaw {
  const outLeg = leg(1, 'c-out-0', 'G101', station('WHN', '武汉', '武汉'),
    station('AOH', '上海虹桥', '上海'), OUT_START, OUT_END, 33600)
  const retLeg = leg(1, 'c-ret-0', 'G201', station('AOH', '上海虹桥', '上海'),
    station('WHN', '武汉', '武汉'), RET_START, RET_END, 33600)
  return {
    ...sampleCanvasRaw({
      segments: [
        segmentRaw(1, ['WHN', '武汉', '武汉'], ['AOH', '上海虹桥', '上海'], '2026-12-25', outLeg),
        segmentRaw(2, ['AOH', '上海虹桥', '上海'], ['WHN', '武汉', '武汉'], '2026-12-26', retLeg),
      ],
      total_price_fen: 134400,
      per_passenger_fen: 67200,
      total_travel_minutes: 480,
      budget_difference_fen: 65600,
      result_set_id: IDS.set,
    }),
    comparison: sampleComparisonRaw(),
    ...overrides,
  } as unknown as ComparableCanvasRaw
}

export const sampleIds = IDS
