import {useState} from 'react'
import {ArrowRightLeft,ChevronDown,TrainFront} from 'lucide-react'
import {clock,dateLabel,duration,quote,seats,type Trip} from './model'

type Leg=ReturnType<typeof quote>['legs'][number]
type Ride=Leg['rides'][number]
function Ticket({r,trip,swap}:{r:Ride,trip:Trip,swap?:(i:number)=>void}){
 const [open,expand]=useState(false)
 const stops=r.stations.slice(1,-1)
 return <section className="stubRail">
   <div className="prRow">
     <strong><TrainFront/>　{r.code}</strong>
     <span>{seats[trip.seat]} × {trip.riders.length}　{swap&&<em>有票</em>}</span>
     {swap&&<button onClick={()=>swap(r.key)} aria-label={'更换'+r.code}><ArrowRightLeft/>换车次</button>}
   </div>
   <div className="prTimes">
     <div><b>{clock(r.start)}</b>{r.stations[0]}</div>
     <button aria-expanded={open} onClick={()=>expand(!open)} aria-label={r.code+'经停站'}>
       {duration(r.minutes)}
       <svg viewBox="0 0 180 14" aria-hidden="true">
         <path d="M6 7H174" stroke="currentColor" strokeWidth="2"/>
         {[6,174].map(x=><circle key={x} cx={x} cy="7" r="5" fill="white" stroke="currentColor" strokeWidth="3"/>)}
         {stops.map((s,i)=><circle key={s} cx={6+(i+1)*168/(stops.length+1)} cy="7" r="3" fill="currentColor"/>)}
       </svg>
       <span>经停 {stops.length} 站 <ChevronDown/></span>
     </button>
     <div><b>{clock(r.end)}{r.end>=1440&&<sup>+1 天</sup>}</b>{r.stations.at(-1)}</div>
   </div>
   {open&&<div className="prStops">{stops.map((s,i)=>{
      const at=r.start+Math.floor(r.minutes*(i+1)/(stops.length+1))
      return <div key={s}>{s}<span>{at>=1440?'次日 ':''}{clock(at)} 到 · {clock(at+2)} 开　停 2 分</span></div>
    })}</div>}
   <div className="prFoot">¥{r.fare} / 人 <b>¥{r.fare*trip.riders.length}</b></div>
 </section>
}
export function Segment({leg,trip,swap}:{leg:Leg,trip:Trip,swap?:(i:number)=>void}){
 const [fold,setFold]=useState(false)
 const name=trip.dates.length===2?(leg.index?'返程':'去程'):'第 '+(leg.index+1)+' 段'
 return <div className="prSegment">
   <button className="prTitle" aria-expanded={!fold} onClick={()=>setFold(!fold)}>
    <i/>{name}<span>{dateLabel(leg.date)}</span>
    <span className="grow"/>{fold?'¥'+leg.cost:leg.gap===null?'直达':'同站换乘'}<ChevronDown/>
   </button>
   {!fold&&leg.rides.map((r,i)=><div key={r.key}>
    {i===1&&<div className="prLink">南京南 · 同站换乘　{leg.gap} 分钟</div>}
    <Ticket r={r} trip={trip} swap={swap}/>
   </div>)}
 </div>
}
