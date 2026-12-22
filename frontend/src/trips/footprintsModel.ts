import {localDate} from '../planner/serverTime'
import type {OrderTicket} from '../services/orders'

// 按城市中心近似定位。最后两项为标签偏移，防止相邻城市重叠。
export const footprintPoints:Record<string,number[]> = {
  武汉:[114.3,30.59,-20,17],上海:[121.47,31.23,12,-1],北京:[116.41,39.9,10,-9],西安:[108.94,34.34,-10,-10],
  成都:[104.07,30.57,-11,-4],重庆:[106.55,29.56,-10,19],广州:[113.26,23.13,-11,2],深圳:[114.06,22.55,10,16],
  南京:[118.8,32.06,-8,-12],杭州:[120.16,30.27,12,17],郑州:[113.63,34.75,9,-9],长沙:[112.94,28.23,-12,13],
}

export function cityDistance(a: string, b: string): number | null {
  const origin = footprintPoints[a]
  const destination = footprintPoints[b]
  if (!origin || !destination) return null
  const [lon,lat] = origin
  const [lng,lati] = destination
  const rad = Math.PI / 180
  return 111.2 * Math.hypot(lati-lat, (lng-lon)*Math.cos((lat+lati)*rad/2))
}

export type FootprintTrack = {
  key: string
  a: string
  b: string
  label: string
  date: string
  km: number | null
  n: number
}

export function buildFootprints(tickets: OrderTicket[]) {
  const completed = tickets.filter(ticket => ticket.status === 'COMPLETED')
    .sort((a,b) => Date.parse(b.departureAt) - Date.parse(a.departureAt))
  const cities = new Set<string>()
  const tracks = new Map<string, FootprintTrack>()
  for (const {trainNumber, originStation, destinationStation, departureAt} of completed) {
    const key = JSON.stringify([trainNumber, originStation.id, destinationStation.id, Date.parse(departureAt)])
    if (tracks.has(key)) continue
    const a = originStation.city
    const b = destinationStation.city
    const km = cityDistance(a,b)
    cities.add(a)
    cities.add(b)
    tracks.set(key, {
      key, a, b, label: `${a} → ${b}`, date: `${localDate(departureAt)} · ${trainNumber}`,
      km: km === null ? null : Math.round(km), n: 1,
    })
  }
  return {cities: [...cities], tracks: [...tracks.values()]}
}
