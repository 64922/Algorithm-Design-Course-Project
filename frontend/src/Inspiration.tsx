import {useEffect,useState} from 'react'
import {ArrowRight,ArrowUpRight,ChevronLeft,ChevronRight,Pause,Play,TrainFront} from 'lucide-react'
import {cityImage} from './Cities'
import {MapArt} from './Art'
import {routes} from './services/routes'

const motion=matchMedia('(prefers-reduced-motion: reduce)')
export function Inspiration({editing,onPlan}:{editing:boolean,onPlan:(q:string)=>void}){
  const [index,setIndex]=useState(0)
  const [playing,setPlaying]=useState(!motion.matches)
  const r=routes[index],photo=cityImage(r.to)
  const pause=()=>setPlaying(false)
  useEffect(()=>{
    if(editing)pause()
  },[editing])
  useEffect(()=>{
    motion.addEventListener('change',pause)
    return ()=>motion.removeEventListener('change',pause)
  },[])
  useEffect(()=>{
    if(!playing||editing)return
    const t=setInterval(()=>setIndex(i=>(i+1)%routes.length),8000)
    return ()=>clearInterval(t)
  },[playing,editing])
  function move(i:number){
    pause()
    setIndex((i+routes.length)%routes.length)
  }
  return <section aria-label="出行灵感" className="inspo">
    <button className="map" onMouseEnter={pause} onFocus={pause} onClick={()=>onPlan(r.prompt)} aria-label={'规划'+r.from+'到'+r.to+'的周末行程'}>
      <div className="scenery" key={index}>
        {photo&&<img src={photo.src} alt={r.to+' · '+photo.place} data-city={r.to}/>}
        <div className="mapHeading"><TrainFront/> 出行灵感 <span>RM — 0{index+1} / 06</span></div>
        <MapArt route={r} index={index}/>
      </div>
      <div className="stub">
        <div>{r.from} <ArrowRight/> {r.to}<ArrowUpRight className="float-right"/></div>
        <p>{r.theme}</p>
        <div className="serial">周六去 · 周日回　 /　 2 人 <i/></div>
      </div>
    </button>
    <div className="controls">
      <button aria-label="上一条路线" onClick={()=>move(index-1)}><ChevronLeft/></button>
      {routes.map((v,i)=><button key={v.to} aria-label={v.from+'至'+v.to} aria-pressed={index===i} onClick={()=>move(i)}><i/></button>)}
      <button aria-label="下一条路线" onClick={()=>move(index+1)}><ChevronRight/></button>
      <button aria-label={playing?'暂停轮播':'播放轮播'} disabled={editing} onClick={()=>setPlaying(!playing)}>{playing?<Pause/>:<Play/>}</button>
    </div>
    {photo&&<div className="credit"><a href={photo.source} target="_blank" rel="noreferrer">{photo.author} · Wikimedia Commons</a>　<a href={photo.link} target="_blank" rel="noreferrer">{photo.license}</a></div>}
  </section>
}
