import {describe, expect, it} from 'vitest'
import {matchRoute, routes} from './routes'

describe('routes', () => {
  it('提供六条灵感路线并覆盖十二座城市', () => {
    expect(routes).toHaveLength(6)
    const cities = new Set(routes.flatMap(route => [route.from, route.to]))
    expect(cities.size).toBe(12)
  })

  it('每座城市只出现在一条路线的端点且方向匹配按原文顺序', () => {
    for (const route of routes) {
      expect(matchRoute(`周末从${route.from}去${route.to}`)).toBe(route)
      expect(matchRoute(`周末从${route.to}去${route.from}`)).toBeUndefined()
    }
    expect(matchRoute('帮我规划一次周末旅行')).toBeUndefined()
  })
})
