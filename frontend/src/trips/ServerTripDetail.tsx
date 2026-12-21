import type {ReactNode} from 'react'
import {Ellipsis} from 'lucide-react'
import {formatYuan} from '../services/canvas'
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
  detail, banner, onManage,
}: {
  detail: TripDetail
  banner: ReactNode
  onManage: () => void
}) {
  const {canvas} = detail
  const segments = [...canvas.segments].sort((a, b) => a.position - b.position)
  const priceText = (value: number | null) => (value === null ? '待核实' : formatYuan(value))
  const budget = budgetInfo(canvas)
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
        <p>暂未关联模拟订单</p>
        <button onClick={onManage}>管理行程 <Ellipsis/></button>
      </aside>
    </div>
  </>
}
