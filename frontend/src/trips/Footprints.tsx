import {useState} from 'react'
import {MapPin,TrainFront,Route} from 'lucide-react'
import {archive,pathOf} from './library'
import {cityImage} from '../Cities'
import {quote} from '../planner/model'
import outline from './china.json'
import {cityDistance, footprintPoints, type FootprintTrack} from './footprintsModel'

const xy=([lon,lat]:number[])=>[(lon-72)*11,(54-lat)*13]
const shape=outline.flat().map(ring=>'M'+ring.map(p=>xy(p).map(v=>v.toFixed(1)).join(',')).join('L')+'Z').join('')
const demoCities=[...new Set(archive.flatMap(p=>pathOf(p.t)))]
const demoTracks:FootprintTrack[]=archive.map(({t},index)=>{
 const [a,b]=pathOf(t)
 const legs=quote(t).legs
 const km=Math.round((cityDistance(a,b) ?? 0)*legs.length)
 return {key:String(index),a,b,km,n:legs.flatMap(l=>l.rides).length,date:t.dates[0],label:a+' ⇄ '+b}
})
function trackPath(a:string,b:string){
 const start=footprintPoints[a],end=footprintPoints[b]
 if(!start||!end) return null
 const [x,y]=xy(start),[u,v]=xy(end)
 return 'M'+x+','+y+' Q'+((x+u)/2+12)+','+((y+v)/2-22)+' '+u+','+v
}

export function Footprints({cities=demoCities,tracks=demoTracks,caption='按已结束的模拟订单统计。里程以城市中心直线距离估算，含返程。点击线路可在地图上突出显示。'}:
 {cities?:string[];tracks?:FootprintTrack[];caption?:string}){
 const [focus,pick]=useState<string|null>(null)
 const distance=tracks.some(track=>track.km===null)
  ? '待核实' : tracks.reduce((s,x)=>s+(x.km ?? 0),0).toLocaleString()
 return <div className="trAtlas">
  <div className="trStats">{[MapPin,TrainFront,Route].map((Icon,i)=><div key={i}><Icon/><div>
  <small>{['到访城市','累计乘车','估算里程'][i]}</small><b>{[cities.length,tracks.reduce((s,x)=>s+x.n,0),distance][i]} <span>{['座','次','km'][i]}</span></b></div></div>)}</div>
  <div className="trMap">
   <figure><svg viewBox="0 0 730 680" role="img" aria-label="中国旅行足迹示意图">
    <path d={shape} stroke="#9dbde5" strokeWidth="1.2" fill="#deebfc" fillRule="evenodd"/>
    {tracks.map(track=>{
     const d=trackPath(track.a,track.b)
     const selected=focus===track.key
     return d&&<path key={track.key} className="trPath" d={d} fill="none" opacity={!focus||selected?1:.18} stroke={selected?'#ed7a20':'#2169d8'} strokeWidth={selected?4:2.5}/>
    })}
    {cities.map(city=>{
     const point=footprintPoints[city]
     if(!point) return null
     const [x,y]=xy(point),[,,dx,dy]=point
     return <g key={city} transform={'translate('+x+' '+y+')'}>
      <circle r="5" fill="#1456be" stroke="white" strokeWidth="2"/>
      <text x={dx} y={dy} textAnchor={dx<0?'end':'start'} fill="#143d7e" fontWeight="600" fontSize="15">{city}</text>
     </g>
    })}
   </svg><figcaption>中国旅行足迹示意图 · 轮廓来自阿里云 DataV · 连线仅示意起讫城市</figcaption></figure>
   <div className="trJourneys"><h3>已完成的旅行</h3>
    {tracks.map(x=><button key={x.key} aria-pressed={focus===x.key} onClick={()=>pick(x.key===focus?null:x.key)}>
     <img src={cityImage(x.b)?.src} alt=""/><span><b>{x.label}</b><small>{x.date}</small></span><small>{x.km===null?'里程待核实':`约 ${x.km} km`}</small></button>)}
    <p>{caption}</p>
   </div>
  </div>
 </div>
}
