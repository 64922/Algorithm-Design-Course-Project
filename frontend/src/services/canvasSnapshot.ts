// 画布快照严格校验：仅接受与已知路线及行程模型一致的结构，非法快照整份忽略。
import {routes, type Route} from './routes'
import {parseCanvasData, type CanvasData} from './canvas'
import type {Trip} from '../planner/model'

type JsonObject = Record<string, unknown>

export type ParsedCanvasSnapshot = {
  trip?: Trip | null
  route?: Route | null
  id?: number
  num?: number
  mode?: number
  serverCanvas?: CanvasData | null
  serverRevision?: number
}

const ROOT_KEYS = ['trip', 'route', 'id', 'num', 'mode', 'serverCanvas', 'serverRevision']
const ROUTE_KEYS = [
  'from',
  'to',
  'theme',
  'stations',
  'options',
  'via',
  'back',
  'prompt',
]
const OPTION_KEYS = [
  'start',
  'minutes',
  'name',
  'price',
  'depart',
  'arrive',
  'duration',
  'train',
]
const BACK_KEYS = ['minutes', 'train', 'arrive', 'duration']
const TRIP_KEYS = [
  'route',
  'scene',
  'name',
  'dates',
  'riders',
  'budget',
  'perPerson',
  'seat',
  'preference',
  'choices',
  'confirmed',
]

function isObject(value: unknown): value is JsonObject {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function hasOnlyKeys(value: JsonObject, keys: readonly string[]): boolean {
  return Object.keys(value).every(key => keys.includes(key))
}

function isInt(value: unknown, min: number, max: number): value is number {
  return (
    typeof value === 'number' &&
    Number.isInteger(value) &&
    value >= min &&
    value <= max
  )
}

function isNumberIn(value: unknown, min: number, max: number): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= min && value <= max
}

function isText(value: unknown, max = 200, min = 1): value is string {
  return typeof value === 'string' && value.trim().length >= min && value.length <= max
}

function sanitizeOption(value: unknown): JsonObject | null {
  if (!isObject(value) || !hasOnlyKeys(value, OPTION_KEYS)) return null
  if (!isInt(value.start, 0, 48 * 60)) return null
  if (!isInt(value.minutes, 1, 48 * 60)) return null
  if (!isText(value.name, 40) || !isText(value.depart, 8) || !isText(value.arrive, 8)) return null
  if (!isText(value.duration, 40) || !isText(value.train, 16)) return null
  if (!isNumberIn(value.price, 0, 10_000_000)) return null
  return {
    start: value.start,
    minutes: value.minutes,
    name: value.name,
    price: value.price,
    depart: value.depart,
    arrive: value.arrive,
    duration: value.duration,
    train: value.train,
  }
}

function sanitizeRoute(value: unknown): Route | null {
  if (!isObject(value) || !hasOnlyKeys(value, ROUTE_KEYS)) return null
  if (
    !isText(value.from, 20) ||
    !isText(value.to, 20) ||
    !isText(value.theme, 120) ||
    !isText(value.via, 20) ||
    !isText(value.prompt, 500)
  ) {
    return null
  }
  if (
    !Array.isArray(value.stations) ||
    value.stations.length < 2 ||
    value.stations.length > 12 ||
    value.stations.some(station => !isText(station, 40))
  ) {
    return null
  }
  if (!Array.isArray(value.options) || value.options.length !== 3) return null
  const options = value.options.map(sanitizeOption)
  if (options.some(option => option === null)) return null
  if (!isObject(value.back) || !hasOnlyKeys(value.back, BACK_KEYS)) return null
  const back = value.back
  if (
    !isInt(back.minutes, 1, 48 * 60) ||
    !isText(back.train, 16) ||
    !isText(back.arrive, 8) ||
    !isText(back.duration, 40)
  ) {
    return null
  }
  const sanitized = {
    from: value.from,
    to: value.to,
    theme: value.theme,
    stations: [...value.stations],
    options,
    via: value.via,
    back: {
      minutes: back.minutes,
      train: back.train,
      arrive: back.arrive,
      duration: back.duration,
    },
    prompt: value.prompt,
  }
  const encoded = JSON.stringify(sanitized)
  return routes.find(route => JSON.stringify(route) === encoded) ?? null
}

function sanitizeTrip(value: unknown): Trip | null {
  if (!isObject(value) || !hasOnlyKeys(value, TRIP_KEYS)) return null
  if (!isInt(value.scene, 0, 6) || !isText(value.name, 200)) return null
  if (
    !Array.isArray(value.dates) ||
    value.dates.length < 1 ||
    value.dates.length > 4 ||
    value.dates.some(
      item => typeof item !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(item),
    )
  ) {
    return null
  }
  if (
    !Array.isArray(value.riders) ||
    value.riders.length < 1 ||
    value.riders.length > 5 ||
    value.riders.some(item => !isText(item, 50))
  ) {
    return null
  }
  if (
    value.budget !== null &&
    !isNumberIn(value.budget, 0, 10_000_000)
  ) {
    return null
  }
  if (
    typeof value.perPerson !== 'boolean' ||
    !isInt(value.seat, 0, 1) ||
    !isInt(value.preference, 0, 2)
  ) {
    return null
  }
  if (
    !Array.isArray(value.choices) ||
    value.choices.length < 1 ||
    value.choices.length > 8 ||
    value.choices.some(item => !isInt(item, 0, 2))
  ) {
    return null
  }
  if ('confirmed' in value && typeof value.confirmed !== 'boolean') return null
  let route: Route | undefined
  if ('route' in value) {
    const parsedRoute = sanitizeRoute(value.route)
    if (!parsedRoute) return null
    route = parsedRoute
  }
  const trip: Trip = {
    scene: value.scene,
    name: value.name,
    dates: [...value.dates],
    riders: [...value.riders],
    budget: value.budget,
    perPerson: value.perPerson,
    seat: value.seat,
    preference: value.preference,
    choices: [...value.choices],
  }
  if (route) trip.route = route
  if (typeof value.confirmed === 'boolean') trip.confirmed = value.confirmed
  return trip
}

export function parseCanvasSnapshot(raw: unknown): ParsedCanvasSnapshot | null {
  if (!isObject(raw) || !hasOnlyKeys(raw, ROOT_KEYS)) return null
  const result: ParsedCanvasSnapshot = {}
  let recognized = false
  if ('trip' in raw) {
    recognized = true
    if (raw.trip === null) result.trip = null
    else {
      const trip = sanitizeTrip(raw.trip)
      if (!trip) return null
      result.trip = trip
    }
  }
  if ('route' in raw) {
    recognized = true
    if (raw.route === null) result.route = null
    else {
      const route = sanitizeRoute(raw.route)
      if (!route) return null
      result.route = route
    }
  }
  if ('id' in raw) {
    recognized = true
    if (!isInt(raw.id, 0, 2)) return null
    result.id = raw.id
  }
  if ('num' in raw) {
    recognized = true
    if (!isInt(raw.num, 1, 5)) return null
    result.num = raw.num
  }
  if ('mode' in raw) {
    recognized = true
    if (!isInt(raw.mode, 0, 2)) return null
    result.mode = raw.mode
  }
  if ('serverCanvas' in raw) {
    recognized = true
    if (raw.serverCanvas === null) {
      result.serverCanvas = null
    } else {
      try {
        result.serverCanvas = parseCanvasData(raw.serverCanvas)
      } catch {
        return null
      }
    }
  }
  if ('serverRevision' in raw) {
    recognized = true
    if (!isInt(raw.serverRevision, 0, 1_000_000_000)) return null
    result.serverRevision = raw.serverRevision
  }
  return recognized ? result : null
}
