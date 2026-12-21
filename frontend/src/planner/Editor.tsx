import {useState} from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import {Check,X} from 'lucide-react'
import {ApiError} from '../services/conversations'
import {getTrip, modifyTrip, type CanvasData} from '../services/canvas'
import {
  buildCanvasChanges,
  CANVAS_SEATS,
  draftFromCanvas,
  estimateCanvasDraft,
  validateCanvasDraft,
  type CanvasBudgetScope,
  type CanvasDraft,
} from '../services/canvasDraft'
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

const BUDGET_SCOPES: [CanvasBudgetScope,string][]=[
  ['TRIP_TOTAL','全程总预算'],
  ['TRIP_PER_PERSON','单人预算'],
  ['SEGMENT_TOTAL','单段合计'],
  ['SEGMENT_PER_PERSON','单段每人'],
]

export function ServerEditor({canvas,close,commitCanvas,notice}:{
  canvas:CanvasData,close:()=>void,commitCanvas:(c:CanvasData)=>void,notice:(m:string)=>void
}){
  const [draft,setDraft]=useState<CanvasDraft>(()=>draftFromCanvas(canvas))
  const [pending,setPending]=useState(false)
  const [error,setError]=useState('')
  const [conflict,setConflict]=useState<{latestRevision:number;latestTripId:string;message:string}|null>(null)
  const defaults=['本人','小王','小李','小张','小陈']
  const names=Array.from({length:5},(_,i)=>canvas.passengers.find(p=>p.position===i+1)?.displayName??defaults[i])
  const invalid=validateCanvasDraft(canvas,draft)
  const changes=buildCanvasChanges(canvas,draft)
  const noChanges=Object.keys(changes).length===0
  const estimate=estimateCanvasDraft(canvas,draft)
  const update=(part:Partial<CanvasDraft>)=>{setDraft({...draft,...part});setError('')}
  async function apply(){
    if(pending||invalid||noChanges)return
    setPending(true);setError('');setConflict(null)
    try{
      const result=await modifyTrip(canvas.planId,{expectedRevision:canvas.revision,changes})
      if(result.canvas){
        commitCanvas(result.canvas)
        notice('已更新行程计划')
        close()
      }else{
        setError('服务未返回最新画布，请稍后重试')
      }
    }catch(caught){
      if(caught instanceof ApiError&&caught.status===409&&caught.code==='REVISION_CONFLICT'){
        const latest=caught.latestRevision??canvas.revision+1
        setConflict({
          latestRevision:latest,
          latestTripId:caught.latestTripId??canvas.planId,
          message:`检测到计划已在其他位置更新（最新版本 ${latest}），本次修改未应用，原计划已保留。`,
        })
      }else{
        setError(caught instanceof Error&&caught.message?caught.message:'修改提交失败，请稍后重试')
      }
    }finally{setPending(false)}
  }
  async function loadLatest(){
    if(!conflict||pending)return
    setPending(true);setError('')
    try{
      const result=await getTrip(conflict.latestTripId)
      if(result.canvas){
        commitCanvas(result.canvas)
        setDraft(draftFromCanvas(result.canvas))
        setConflict(null)
        notice(`已加载最新版本 ${result.canvas.revision}`)
      }else{
        setError('最新计划画布暂不可用')
      }
    }catch(caught){
      setError(caught instanceof Error&&caught.message?caught.message:'加载最新版本失败，请稍后重试')
    }finally{setPending(false)}
  }
  return <Dialog.Root open onOpenChange={value=>{if(!value&&!pending)close()}}>
    <Dialog.Portal><Dialog.Overlay className="overlay"/><Dialog.Content className="prEditor" aria-describedby={undefined}>
      <Dialog.Title>调整出行条件</Dialog.Title>
      <Dialog.Close aria-label="关闭编辑" disabled={pending}><X/></Dialog.Close>
      <fieldset disabled={pending}>
        <div className="prDates">{draft.dates.map((date,index)=><label key={index}>
          {canvas.tripType==='ROUND_TRIP'&&index===1?'返回日期':'第 '+(index+1)+' 段出发'}
          <input type="date" value={date} onChange={event=>update({dates:draft.dates.map((value,i)=>i===index?event.target.value:value)})}/>
        </label>)}</div>
        <div className="prRow">乘车人　{draft.passengerCount} / 5</div>
        <div className="prPeople">{names.map((name,index)=>{
          const position=index+1,picked=position<=draft.passengerCount
          return <button key={position} aria-pressed={picked} onClick={()=>update({passengerCount:picked&&position===draft.passengerCount?Math.max(1,position-1):position})}>{picked&&<Check/>}{name}</button>
        })}</div>
        <div className="prDates">
          <label>预算（元）<input type="number" min="0" value={draft.budgetYuan} placeholder="不限" onChange={event=>update({budgetYuan:event.target.value})}/></label>
          <label>预算类型<select value={draft.budgetScope} onChange={event=>update({budgetScope:event.target.value as CanvasBudgetScope})}>{BUDGET_SCOPES.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
          <label>席别<select value={draft.seatType} onChange={event=>update({seatType:event.target.value})}>{CANVAS_SEATS.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
        </div>
        <div className="prEstimate" aria-live="polite">{estimate.text}</div>
        {conflict&&<div className="prConflict" role="alert">
          <span>{conflict.message}</span>
          <button onClick={()=>void loadLatest()} disabled={pending}>加载最新版本</button>
        </div>}
        {error&&<div className="prConflict" role="alert">{error}</div>}
        <div className="prRow">
          <button onClick={close} disabled={pending}>放弃修改</button>
          <button className="prPrimary" disabled={!!invalid||noChanges||pending} onClick={()=>void apply()}>{pending?'正在提交…':'应用修改'}</button>
        </div>
      </fieldset>
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>
}
