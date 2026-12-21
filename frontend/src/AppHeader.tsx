import {PanelRight,RotateCcw} from 'lucide-react'
import {Review} from './compare/Compare'
import type {useCompare} from './compare/useCompare'
import {sample,names,type Trip} from './planner/model'
import {scenes,failures} from './services/dialogue'
import type {Route} from './services/routes'
import type {useServerCanvas} from './services/useServerCanvas'
import {TripReview} from './trips/Trips'
import type {useLibrary} from './trips/library'

type Props = {
  home: boolean
  page: number
  title?: string
  nav: string[]
  studio: number
  entry: string | null | undefined
  library: ReturnType<typeof useLibrary>
  launchLibrary: (i: number) => void
  layout: string | null | undefined
  compare: ReturnType<typeof useCompare>
  launchCompare: (i: number, j: number) => void
  planScene: number | null | undefined
  trip?: Trip
  launchPlan: (t: Trip, reopen?: boolean) => void
  review: boolean
  scene: number
  failure: number
  launch: (n: number, reason?: number) => void
  formal: boolean
  serverCanvas: ReturnType<typeof useServerCanvas>
  current?: Route
  reading: number
  citationReader: unknown
  mode: number
  setMode: (mode: number) => void
  setPage: (page: number) => void
}

export function AppHeader({
  home, page, title, nav, studio, entry, library, launchLibrary, layout, compare,
  launchCompare, planScene, trip, launchPlan, review, scene, failure, launch, formal,
  serverCanvas, current, reading, citationReader, mode, setMode, setPage,
}: Props) {
  return <header className={home?'landing':''}><b>{!page&&title?title:nav[page]}</b><div className="grow"/>
    {!!studio&&<div className="planTools trTools">{[2,3,4].map(i=><button key={i} aria-pressed={page===i} onClick={()=>{setPage(i);setMode(0)}}>{nav[i]}</button>)}</div>}
    {!!entry&&<TripReview l={library} launch={launchLibrary}/>}
    {!!layout&&<Review c={compare} launch={launchCompare}/>}
    {!!planScene&&<div className="planTools">
      <select value={trip?.scene??-1} aria-label="规划场景" onChange={e=>launchPlan(sample(+e.target.value))}>
        <option value={-1} disabled>规划场景</option>{names.map((v,i)=><option value={i} key={i}>0{i+1}　{v}</option>)}
      </select>
      <button title="重置规划场景" onClick={()=>launchPlan(sample(trip?.scene??1))}><RotateCcw/></button>
    </div>}
    {review&&<div className="scenarioBar">
      <select aria-label="体验场景" value={scene} onChange={e=>launch(Number(e.target.value))}>
        <option value={0} disabled>体验场景</option>
        {scenes.map(([name],i)=><option key={name} value={i+1}>0{i+1}　{name}</option>)}
      </select>
      {scene===6&&<select aria-label="异常类型" value={failure} onChange={e=>launch(6,Number(e.target.value))}>{failures.map(([name],i)=><option key={name} value={i}>{name}</option>)}</select>}
      {!!scene&&<button title="重播场景" onClick={()=>launch(scene,failure)}><RotateCcw/>重播</button>}
    </div>}
    <span className="flag">模拟数据</span>
    {!page&&(current||trip||(formal&&serverCanvas.canvas))&&!reading&&!citationReader&&!mode&&<button aria-label="打开画布" onClick={()=>setMode(1)}><PanelRight/></button>}
  </header>
}
