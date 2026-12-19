import type {Route} from './services/routes'
import React from 'react'
export function Mark(){
 return <span aria-hidden className="mark"/>
}
export function MapArt({route,index}:{route:Route,index:number}){
 const labels=[route.from,...route.stations.slice(1,-1),route.to]
 const heights=[
   [123,123,54,54,100],[55,102,102,49,49],[105,57,57,117,117],
   [59,59,118,118],[116,65,65,116,63],[93,46,98,98,48]
 ][index]
 const points=labels.map((_,i)=>[48+i*344/(labels.length-1),heights[i]])
 return <svg viewBox="0 0 440 174" className="routeArt" aria-hidden>
  <path d="M-5 114Q90 27 212 89T450 76" fill="none" stroke="#97d8fc" opacity=".48" strokeWidth="12"/>
  <polyline className="routeLine" pathLength="1" points={points.join(' ')} fill="none" stroke="var(--blue)" strokeLinejoin="round" strokeWidth="6"/>
  {points.map(([x,y],i)=>{
    const end=i===0||i===labels.length-1
    return <g key={i} className="routeStop" style={{"--arrival":(.15+i*.82/(points.length-1))+"s"} as React.CSSProperties}>
      <circle cx={x} cy={y} r={end?10:6} fill="white" stroke="var(--blue)" strokeWidth="4"/>
      {end&&<circle cx={x} cy={y} r="4" fill="var(--blue)"/>}
      <text x={x} y={y+(y>85?34:-20)} textAnchor="middle" fontSize={end?19:15} fontWeight={end?700:500} fill="#102e57">{labels[i]}</text>
    </g>
  })}
 </svg>
}
