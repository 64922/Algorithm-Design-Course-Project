import {useState} from 'react'
import {MapPin,TrainFront,Route} from 'lucide-react'
import {archive,pathOf} from './library'
import {cityImage} from '../Cities'
import {quote} from '../planner/model'
import outline from './china.json'

// 按城市中心近似定位。最后两项为标签偏移，防止相邻城市重叠。
const points:Record<string,number[]>={
 武汉:[114.3,30.59,-20,17],上海:[121.47,31.23,12,-1],北京:[116.41,39.9,10,-9],西安:[108.94,34.34,-10,-10],
 成都:[104.07,30.57,-11,-4],重庆:[106.55,29.56,-10,19],广州:[113.26,23.13,-11,2],深圳:[114.06,22.55,10,16],
 南京:[118.8,32.06,-8,-12],杭州:[120.16,30.27,12,17],郑州:[113.63,34.75,9,-9],长沙:[112.94,28.23,-12,13]
}
const xy=([lon,lat]:number[])=>[(lon-72)*11,(54-lat)*13]
const shape=outline.flat().map(ring=>'M'+ring.map(p=>xy(p).map(v=>v.toFixed(1)).join(',')).join('L')+'Z').join('')
const cities=[...new Set(archive.flatMap(p=>pathOf(p.t)))]
const tracks=archive.map(({t})=>{
 const [a,b]=pathOf(t),[x,y]=xy(points[a]),[u,v]=xy(points[b])
 const d='M'+x+','+y+' Q'+((x+u)/2+12)+','+((y+v)/2-22)+' '+u+','+v
 const legs=quote(t).legs
 const [lon,lat]=points[a],[lng,lati]=points[b]
 const rad=Math.PI/180
 const km=Math.round(111.2*Math.hypot(lati-lat,(lng-lon)*Math.cos((lat+lati)*rad/2))*legs.length)
 return {a,b,d,km,n:legs.flatMap(l=>l.rides).length,t}
})
export function Footprints(){
 const [focus,pick]=useState(-1)
 return <div className="trAtlas">
  <div className="trStats">{[MapPin,TrainFront,Route].map((Icon,i)=><div key={i}><Icon/><div>
  <small>{['到访城市','累计乘车','估算里程'][i]}</small><b>{[cities.length,tracks.reduce((s,x)=>s+x.n,0),tracks.reduce((s,x)=>s+x.km,0).toLocaleString()][i]} <span>{['座','次','km'][i]}</span></b></div></div>)}</div>
  <div className="trMap">
   <figure><svg viewBox="0 0 730 680" role="img" aria-label="中国旅行足迹示意图">
    <path d={shape} stroke="#9dbde5" strokeWidth="1.2" fill="#deebfc" fillRule="evenodd"/>
    {tracks.map((x,i)=><path key={i} className="trPath" d={x.d} fill="none" opacity={focus<0||focus===i?1:.18} stroke={focus===i?'#ed7a20':'#2169d8'} strokeWidth={focus===i?4:2.5}/>)}
    {cities.map(city=>{
     const [x,y]=xy(points[city]),[,,dx,dy]=points[city]
     return <g key={city} transform={'translate('+x+' '+y+')'}>
      <circle r="5" fill="#1456be" stroke="white" strokeWidth="2"/>
      <text x={dx} y={dy} textAnchor={dx<0?'end':'start'} fill="#143d7e" fontWeight="600" fontSize="15">{city}</text>
     </g>
    })}
   </svg><figcaption>中国旅行足迹示意图 · 轮廓来自阿里云 DataV · 连线仅示意起讫城市</figcaption></figure>
   <div className="trJourneys"><h3>已完成的旅行</h3>
    {tracks.map((x,i)=><button key={i} aria-pressed={focus===i} onClick={()=>pick(i===focus?-1:i)}>
     <img src={cityImage(x.b)?.src} alt=""/><span><b>{x.a} ⇄ {x.b}</b><small>{x.t.dates[0]}</small></span><small>约 {x.km} km</small></button>)}
    <p>按已结束的模拟订单统计。里程以城市中心直线距离估算，含返程。点击线路可在地图上突出显示。</p>
   </div>
  </div>
 </div>
}
