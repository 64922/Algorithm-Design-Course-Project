import {useEffect, useState, type ReactNode} from 'react'
import {ArrowRight, Ellipsis} from 'lucide-react'
import {formatYuan} from '../services/canvas'
import {listOrders, orderErrorMessage, type OrderSummary} from '../services/orders'
import type {TripDetail} from '../services/trips'
import {SegmentBlock} from '../planner/ServerTicket'
import {
  budgetInfo,
  formatMinutes,
  seatLabelOf,
  stayMinutes,
} from './serverTripsModel'
import './trips.css'

export function ServerTripDetail({
  detail, banner, onManage, onOpenOrder,
}: {
  detail: TripDetail
  banner: ReactNode
  onManage: () => void
  onOpenOrder?: (orderId: string) => void
}) {
  const {canvas} = detail
  const segments = [...canvas.segments].sort((a, b) => a.position - b.position)
  const priceText = (value: number | null) => (value === null ? '待核实' : formatYuan(value))
  const budget = budgetInfo(canvas)
  const [orders, setOrders] = useState<OrderSummary[] | null>(null)
  const [orderError, setOrderError] = useState('')
  const [orderToken, setOrderToken] = useState(0)
  useEffect(() => {
    let cancelled = false
    setOrders(null)
    setOrderError('')
    void listOrders({tripId: detail.plan.id}).then(result => {
      if (!cancelled) setOrders(result)
    }).catch(caught => {
      if (!cancelled) setOrderError(orderErrorMessage(caught, '关联订单加载失败，请稍后重试'))
    })
    return () => { cancelled = true }
  }, [detail.plan.id, orderToken])
  return <>
    {banner}
    <div className="trDetails">
      <div className="trTime"><h3>行程时间线</h3>
        {segments.map((segment, index) => {
          const previous = index > 0 ? segments[index - 1] : null
          const previousLegs = previous ? [...previous.legs].sort((a, b) => a.position - b.position) : []
          const currentLegs = [...segment.legs].sort((a, b) => a.position - b.position)
          const arrival = previousLegs.at(-1)?.arrivalAt
          const departure = currentLegs[0]?.departureAt
          const stay = arrival && departure ? stayMinutes(arrival, departure) : null
          return <div key={segment.position}>
            {previous && <div className="prStay">
              {previous.destination.city}停留 · {stay === null ? '停留时间待核实' : formatMinutes(stay)}
            </div>}
            <SegmentBlock segment={segment} canvas={canvas}/>
          </div>
        })}
      </div>
      <aside><h3>费用摘要</h3>
        <p>{canvas.passengers.map(item => item.displayName).join('、')} · {seatLabelOf(canvas)}</p>
        {segments.map(segment => <div key={segment.position}>
          {segment.origin.city} → {segment.destination.city}
          <b>{priceText(segment.costFen)}</b>
        </div>)}
        <div>全程合计<strong>{priceText(canvas.totalPriceFen)}</strong></div>
        <div>人均费用<b>{priceText(canvas.perPassengerFen)}</b></div>
        {budget !== null && <div>{budget.prefix}<b>{budget.amountText}</b></div>}
        <h3>关联订单</h3>
        {orders === null && !orderError ? <p role="status">正在查询关联订单…</p>
          : orderError ? <p role="alert">{orderError} <button onClick={() => setOrderToken(v => v + 1)}>重试</button></p>
          : orders && orders.length > 0 ? orders.map(order =>
            <button key={order.orderId} onClick={() => onOpenOrder?.(order.orderId)}>
              {order.orderNumber} <ArrowRight/>
            </button>)
          : <p>暂未关联模拟订单</p>}
        <button onClick={onManage}>管理行程 <Ellipsis/></button>
      </aside>
    </div>
  </>
}
