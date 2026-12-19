import {useEffect,useRef,useState} from 'react'
import {Bookmark,CalendarDays,Check,ChevronDown,Columns2,Ellipsis,SlidersHorizontal,Users,X} from 'lucide-react'
import {CityPhoto} from '../Cities'
import {Editor} from './Editor'
import {Segment} from './Ticket'
import {alternatives,dateLabel,destinations,duration,origin,preferences,quote,seats,summary,type Trip} from './model'
import './planner.css'

type Props={
 trip:Trip,width:number,resize:(v:number)=>void,
 tab:(n:number)=>void,commit:(t:Trip)=>void,save:()=>void,saved:boolean,notice:(s:string)=>void
}
export function Planner({trip,width,resize,tab,commit,save,saved,notice}:Props){
 const [photo,pick]=useState(0),[compact,shrink]=useState(false)
 const [draft,edit]=useState<Trip>(),[swap,choose]=useState(-1),[pending,wait]=useState(false)
 const [more,menu]=useState(false),[rename,setRename]=useState(false)
 const timer=useRef<number|undefined>(undefined)
 useEffect(()=>()=>clearTimeout(timer.current),[])
 const cities=destinations(trip)
 const result=quote(trip),{legs,total,left,budget}=result
 const compare=alternatives(trip)
 const floor=Math.min(...compare.map(o=>o.total))
 const over=left!==null&&left<0
 const percent=budget===null?0:budget===0?100:Math.round(total/budget*1000)/10
 const days=1+(Date.parse(trip.dates.at(-1)!)-Date.parse(trip.dates[0]))/86400000+(legs.at(-1)!.rides.at(-1)!.end>=1440?1:0)
 const body=useRef<HTMLDivElement>(null)
 function start(i=-1){choose(i);edit(trip);menu(false)}
 function apply(){
   if(!draft||pending)return
   wait(true)
   timer.current=window.setTimeout(()=>{
     commit(draft);wait(false);edit(undefined);notice('已更新模拟行程')
   },650)
 }
 const revision=trip.choices.every(i=>i===trip.preference)?preferences[trip.preference]:'自选车次'
 return <aside className={'planner'+(compact?' prSmall':'')} style={{width:width+'%'}} aria-label="行程画布">
  <div className="grip" role="separator" aria-orientation="vertical" aria-label="调整画布宽度" tabIndex={0}
    aria-valuemin={42} aria-valuemax={61} aria-valuenow={Math.round(width)}
    onKeyDown={e=>{if(e.key==='ArrowRight')resize(width-2);if(e.key==='ArrowLeft')resize(width+2)}}
    onPointerDown={e=>e.currentTarget.setPointerCapture(e.pointerId)}
    onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))resize((innerWidth-e.clientX)/(innerWidth-72)*100)}}/>
  <div className="prTop"><b>行程画布</b><span>{compact?origin(trip)+' → '+cities.join(' → ')+' · '+trip.riders.length+' 人':trip.name}</span>
    <button aria-label="关闭画布" onClick={()=>tab(0)}><X/></button>
  </div>
  <div className="prBody" ref={body} onScroll={e=>shrink(e.currentTarget.scrollTop>108)}>
    <div className="prCover">
     <CityPhoto city={cities[photo]??cities[0]}/>
     <div className="prHeading"><small>RAILMIND　/　{trip.dates.length===2?'ROUND TRIP':trip.dates.length===1?'ONE WAY':'MULTI-CITY'}</small>
      <h2>{origin(trip)} {trip.dates.length===2?'⇄':'→'} {cities.join(' → ')}</h2>
      <p>{dateLabel(trip.dates[0])}　·　{days} 天　·　{trip.riders.length} 人</p>
     </div>
     {cities.length>1&&<div className="prDest">{cities.map((c,i)=><button key={c} aria-pressed={photo===i} onClick={()=>pick(i)}>{c}</button>)}</div>}
    </div>
    <div className="prFilters">
     <button onClick={()=>start()} title="调整日期"><CalendarDays/>{trip.dates.map(d=>d.slice(5).replace('-','/')).join(' – ')}</button>
     <button onClick={()=>start()} title={trip.riders.join('、')}><Users/>{trip.riders.length} 人</button>
     <button onClick={()=>start()}>{trip.budget===null?'不限预算':(trip.perPerson?'人均':'预算')+' ¥'+trip.budget}</button>
     <button onClick={()=>start()}>{seats[trip.seat]}</button>
     <button onClick={()=>start()} aria-label="编辑条件"><SlidersHorizontal/>{revision}</button>
    </div>
    {over&&<section className="prAlert">
      <b>{budget!<floor?'预算内没有可行组合':'当前方案超出预算'} · 超出 ¥{-left}</b>
      <p>可用组合最低 ¥{floor}。{budget!<floor?'可提高预算或减少人数，当前计划已保留。':'可以对比价格更低的组合。'}</p>
      <button onClick={()=>start()}>调整预算</button>
    </section>}
     {legs.map((leg,i)=><div key={i}>
      {i>0&&<div className="prStay">{legs[i-1].city}停留 · {duration((Date.parse(leg.date)-Date.parse(legs[i-1].date))/60000+leg.rides[0].start-legs[i-1].rides.at(-1)!.end)}</div>}
      <Segment trip={trip} leg={leg} swap={start}/>
     </div>)}
     <div className="prReasons">
      <b>{over?'行程说明':'为什么选这套方案？'}</b>
      {result.reasons.slice(0,2).map(v=><p key={v}>{v}</p>)}
      <details><summary>查看计算依据 <ChevronDown/></summary>{result.reasons.slice(2).map(v=><p key={v}>{v}</p>)}</details>
     </div>
     <section className="prCosts">
      <b>铁路费用</b>
      {legs.map(l=><div key={l.index}>{l.rides[0].stations[0]} → {l.rides.at(-1)!.stations.at(-1)}<span>¥{l.cost}</span></div>)}
      <div>人均 ¥{total/trip.riders.length}<b>全程 ¥{total}</b></div>
      {budget!==null&&<div className={'prBudget '+(over?'over':percent>=90?'near':'')}>
       <div><i style={{width:Math.min(100,percent)+'%'}}/></div>
       <span>总预算 ¥{budget} {budget>0?'· '+percent+'%':''}</span><b>{over?'超出':'剩余'} ¥{Math.abs(left!)}</b>
      </div>}
     </section>
  </div>
  <div className="prDock">
    <div><small>全程参考价</small><b key={total}>¥{total}</b></div>
    <button title="对比方案" onClick={()=>{tab(2);body.current?.scrollTo(0,0)}}><Columns2/>对比方案</button>
    <button className="prPrimary" onClick={save}>{saved?<Check/>:<Bookmark/>}{saved?'已保存':'保存计划'}</button>
    <button title="更多操作" aria-expanded={more} onClick={()=>{menu(!more);setRename(false)}}><Ellipsis/></button>
    {more&&<div className="prMenu">
      {rename?<form onSubmit={e=>{
       e.preventDefault()
       const name=String(new FormData(e.currentTarget).get('name')).trim()
       if(name){commit({...trip,name});menu(false)}
      }}><input aria-label="计划名称" autoFocus name="name" defaultValue={trip.name} maxLength={24}/><button>确定</button></form>:<>
      <button onClick={async()=>{try{await navigator.clipboard.writeText(summary(trip));notice('摘要已复制')}catch{notice('剪贴板不可用')}menu(false)}}>复制行程摘要</button>
      <button onClick={()=>setRename(true)}>重命名</button>
      </>}
    </div>}
  </div>
  {draft&&<Editor trip={draft} swap={swap} pending={pending} close={()=>edit(undefined)} update={edit} apply={apply}/>}
 </aside>
}
