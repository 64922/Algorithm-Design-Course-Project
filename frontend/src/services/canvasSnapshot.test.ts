import {describe, expect, it} from 'vitest'
import {routes} from './routes'
import {sample} from '../planner/model'
import {parseCanvasSnapshot} from './canvasSnapshot'

describe('画布快照严格校验', () => {
  it('接受正常快照并保留已知路线对象，空值可清除当前选择', () => {
    const trip = {...sample(1), route: routes[0]}
    const parsed = parseCanvasSnapshot({
      trip,
      route: routes[0],
      id: 1,
      num: 2,
      mode: 1,
    })
    expect(parsed).not.toBeNull()
    expect(parsed?.route).toBe(routes[0])
    expect(parsed?.trip).toMatchObject({
      scene: 1,
      name: trip.name,
      dates: trip.dates,
      riders: trip.riders,
      budget: trip.budget,
      seat: 0,
      preference: 0,
      choices: trip.choices,
    })
    expect(parsed?.trip?.route).toBe(routes[0])
    expect(parsed?.id).toBe(1)
    expect(parsed?.num).toBe(2)
    expect(parsed?.mode).toBe(1)

    const cleared = parseCanvasSnapshot({trip: null, route: null, id: 0, num: 2, mode: 0})
    expect(cleared).toEqual({trip: null, route: null, id: 0, num: 2, mode: 0})
  })

  it('非法字段、枚举、范围、未知路线或损坏行程整份忽略', () => {
    const base = {trip: sample(1), route: routes[0], id: 0, num: 2, mode: 1}
    const invalidSnapshots: unknown[] = [
      null,
      'bad',
      [],
      {...base, mode: 9},
      {...base, mode: 1.5},
      {...base, id: -1},
      {...base, id: 3},
      {...base, num: 0},
      {...base, num: 6},
      {...base, num: '2'},
      {...base, trip: 'bad'},
      {...base, trip: {...sample(1), scene: 99}},
      {...base, trip: {...sample(1), seat: 2}},
      {...base, trip: {...sample(1), preference: 3}},
      {...base, trip: {...sample(1), budget: -1}},
      {...base, trip: {...sample(1), riders: []}},
      {...base, trip: {...sample(1), choices: [0, 9]}},
      {...base, trip: {...sample(1), dates: ['not-a-date']}},
      {...base, trip: {...sample(1), confirmed: 'yes'}},
      {...base, route: {from: '武汉'}},
      {...base, route: {...routes[0], from: '火星'}},
      {...base, route: {...routes[0], options: [{...routes[0].options[0], price: -1}]}},
      {...base, route: {...routes[0], back: {...routes[0].back, minutes: '1'}}},
      {mode: 1, route: 'bad'},
    ]
    for (const snapshot of invalidSnapshots) {
      expect(parseCanvasSnapshot(snapshot), JSON.stringify(snapshot)).toBeNull()
    }
    expect(parseCanvasSnapshot({unrelated: 'x'})).toBeNull()
  })
})
