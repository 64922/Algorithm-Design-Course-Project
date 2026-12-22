import {useEffect, useState} from 'react'
import {getOrderDetail, listOrders, orderErrorMessage, type OrderTicket} from '../services/orders'
import {Footprints} from './Footprints'
import {buildFootprints} from './footprintsModel'

export function ServerFootprints({today,onBack}: {today:string;onBack:()=>void}) {
  const [data, setData] = useState<ReturnType<typeof buildFootprints> | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let current = true
    async function load() {
      try {
        const summaries = await listOrders()
        const tickets: OrderTicket[] = []
        for (const order of summaries) {
          if (!current) return
          if (order.status === 'REFUNDED' || (today && order.departureDate && order.departureDate > today)) continue
          const detail = await getOrderDetail(order.orderId)
          tickets.push(...detail.tickets)
        }
        if (current) {
          setError('')
          setData(buildFootprints(tickets))
        }
      } catch (caught) {
        if (current) setError(orderErrorMessage(caught, '加载足迹失败，请稍后重试'))
      }
    }
    void load()
    return () => {current = false}
  }, [attempt,today])

  if (error) return <div className="trEmpty" role="alert"><h2>旅行足迹加载失败</h2><p>{error}</p>
    <button className="primary" onClick={() => {setError(''); setAttempt(value => value + 1)}}>重试</button>
  </div>
  if (!data) return <div className="trEmpty" role="status"><h2>正在加载旅行足迹…</h2></div>
  if (!data.tracks.length) return <div className="trEmpty"><h2>还没有已完成的旅行</h2>
    <p>完成模拟乘车后，足迹会按已完成的乘车区间统计。</p>
    <button className="primary" onClick={onBack}>返回行程计划</button>
  </div>
  return <Footprints {...data} caption="按已完成的模拟乘车区间统计。里程以城市中心直线距离估算，含返程。点击线路可在地图上突出显示。"/>
}
