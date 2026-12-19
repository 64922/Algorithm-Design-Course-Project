import * as Dialog from '@radix-ui/react-dialog'
import {Check,X} from 'lucide-react'
import {people,preferences,quote,seats,clock,type Trip} from './model'
export function Editor({trip,swap,pending,update,close,apply}:{
 trip:Trip,swap:number,pending:boolean,update:(t:Trip)=>void,close:()=>void,apply:()=>void
}){
 const q=quote(trip)
 const change=(part:Partial<Trip>)=>update({...trip,...part,confirmed:false})
 const ride=q.legs.flatMap(l=>l.rides)[swap]
 const invalid=!trip.riders.length||trip.dates.some(d=>!d)||!!q.invalid||trip.budget!==null&&trip.budget<0
 return <Dialog.Root open onOpenChange={v=>{if(!v&&!pending)close()}}>
  <Dialog.Portal><Dialog.Overlay className="overlay"/><Dialog.Content className="prEditor" aria-describedby={undefined}>
    <Dialog.Title>{ride?'更换车次':'调整出行条件'}</Dialog.Title>
    <Dialog.Close aria-label="关闭编辑" disabled={pending}><X/></Dialog.Close>
    <fieldset disabled={pending}>
    {ride?<>{ride.options.map((o,i)=>{
       const next={...trip,choices:trip.choices.map((v,k)=>k===swap?i:v),confirmed:false}
       const warning=quote(next).invalid
       return <button key={i} className="prChoice" aria-pressed={trip.choices[swap]===i} disabled={!!warning} onClick={()=>update(next)}>
        <strong>{o.code}　{clock(o.start)} — {clock(o.end)}{o.end>=1440?' 次日':''}</strong>　¥{o.fare}/人
        <p>{warning||preferences[i]+' · '+seats[trip.seat]+' · 模拟余票 '+o.available+' 张'}</p>
       </button>
    })}</>:<>
    <div className="prDates">{trip.dates.map((d,i)=><label key={i}>{trip.dates.length===2&&i===1?'返回日期':'第 '+(i+1)+' 段出发'}
      <input type="date" value={d} onChange={e=>change({dates:trip.dates.map((v,j)=>i===j?e.target.value:v)})}/>
    </label>)}</div>
    <div className="prRow">乘车人　{trip.riders.length} / 5</div>
    <div className="prPeople">{people.map(p=>{
      const picked=trip.riders.includes(p)
      return <button key={p} aria-pressed={picked} onClick={()=>change({riders:picked?trip.riders.filter(v=>v!==p):[...trip.riders,p]})}>{picked&&<Check/>}{p}</button>
    })}</div>
    <div className="prDates">
     <label>预算（元）<input type="number" min="0" value={trip.budget??''} placeholder="不限" onChange={e=>change({budget:e.target.value===''?null:Number(e.target.value)})}/></label>
     <label>预算类型<select value={+trip.perPerson} onChange={e=>change({perPerson:e.target.value==='1'})}><option value="0">全程总预算</option><option value="1">单人预算</option></select></label>
     <label>席别<select value={trip.seat} onChange={e=>change({seat:+e.target.value})}>{seats.map((v,i)=><option key={v} value={i}>{v}</option>)}</select></label>
     <label>偏好<select value={trip.preference} onChange={e=>change({preference:+e.target.value,choices:trip.choices.map(()=>+e.target.value)})}>{preferences.map((v,i)=><option key={v} value={i}>{v}</option>)}</select></label>
    </div></>}
    <div className="prEstimate" aria-live="polite">{invalid?q.invalid||'请检查乘车人、日期和预算':'暂估 ¥'+q.total+(q.left===null?'':q.left<0?'　超出 ¥'+(-q.left):'　剩余 ¥'+q.left)}</div>
    <div className="prRow"><button onClick={close}>放弃修改</button><button className="prPrimary" disabled={invalid} onClick={apply}>{pending?'正在模拟查询…':'应用修改'}</button></div>
    </fieldset>
  </Dialog.Content></Dialog.Portal>
 </Dialog.Root>
}
