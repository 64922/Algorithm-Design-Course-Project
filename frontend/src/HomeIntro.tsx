import type {ReactNode} from 'react'
import {ArrowUpRight,BookOpen,MapPinned,Tickets} from 'lucide-react'
import {Inspiration} from './Inspiration'
import type {MessageSource} from './services/conversations'

export function HomeIntro({
  composer,formal,input,voice,dialog,fill,send,updateSource,suggestions,
}:{
  composer:ReactNode
  formal:boolean
  input:string
  voice:boolean
  dialog:string
  fill:(value:string)=>void
  send:(raw:string,reset?:boolean,pick?:number,people?:number,key?:number)=>void
  updateSource:(next:MessageSource)=>void
  suggestions:string[]
}){
  const icons=[MapPinned,Tickets,BookOpen]
  return <div className="intro B">
  <div className="introText">
  <small><span className="miniLine"/> RAILMIND　/　出行工作台</small>
  <h1>你的下一站，<br/>在哪里<span>？</span></h1>
  <p>从一句话开始，规划一趟铁路旅行。</p>
  {composer}
  <div className="suggestions">{suggestions.map((q,i)=>{
  const Icon=icons[i]
  return <button key={q} onClick={()=>{if(formal)updateSource('text');fill(q)}}><Icon/>{q}<ArrowUpRight/></button>
  })}</div>
  </div>
  <Inspiration editing={!!input||voice||!!dialog} onPlan={q=>send(q,true)}/>
  </div>
}
