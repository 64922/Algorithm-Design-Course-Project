import type {Dispatch, ReactNode, SetStateAction} from 'react'
import {CitationReader} from './CitationReader'
import {Reader} from './Chat'
import {Compare} from './compare/Compare'
import {ServerCompare} from './compare/ServerCompare'
import type {useCompare} from './compare/useCompare'
import type {useServerCompareView} from './compare/serverCompareState'
import {ServerPlanner} from './planner/ServerPlanner'
import {Planner} from './planner/Planner'
import type {Trip} from './planner/model'
import type {KnowledgeCitation} from './services/citations'
import type {useServerCanvas} from './services/useServerCanvas'
import type {useLibrary} from './trips/library'

type CitationSelection = {index: number; citations: KnowledgeCitation[]}

type Props = {
  citationReader: CitationSelection | null
  setCitationReader: Dispatch<SetStateAction<CitationSelection | null>>
  reading: number
  readSource: (index: number) => void
  mode: number
  setMode: Dispatch<SetStateAction<number>>
  formal: boolean
  serverCanvas: ReturnType<typeof useServerCanvas>
  serverCompare: ReturnType<typeof useServerCompareView>
  notice: (message: string) => void
  retryServerCompare: () => void
  width: number
  setWidth: Dispatch<SetStateAction<number>>
  trip: Trip | undefined
  querying?: boolean
  compare: ReturnType<typeof useCompare>
  active: number
  adopt: (trip: Trip) => void
  updateTrip: (trip: Trip) => void
  library: ReturnType<typeof useLibrary>
  storeTrip: (trip: Trip) => void
  panel: ReactNode
  conversationId?: string | null
  resumedTripId?: string | null
}

export function WorkspacePanel({
  citationReader, setCitationReader, reading, readSource, mode, setMode, formal,
  serverCanvas, serverCompare, notice, retryServerCompare, width, setWidth, trip,
  querying, compare, active, adopt, updateTrip, library, storeTrip, panel,
  conversationId = null, resumedTripId = null,
}: Props) {
  const resize = (value: number) => setWidth(Math.max(42, Math.min(61, value)))
  function adoptServer() {
    setMode(1)
    serverCompare.setWide(false)
    notice('已采用方案，行程已更新')
  }
  const applyServerCanvas = (
    next: Parameters<typeof serverCanvas.applyCanvas>[0],
    options?: {allowNewPlan?: boolean},
  ) => {
    if (serverCanvas.applyCanvas(next, {allowNewPlan: options?.allowNewPlan === true})) {
      setMode(prev => prev || 1)
    }
  }
  return <>
    {citationReader ? <CitationReader citations={citationReader.citations}
      selectedIndex={citationReader.index}
      select={index => setCitationReader({...citationReader, index})}
      close={() => setCitationReader(null)}/>
      : reading ? <Reader selected={reading} select={readSource} close={() => readSource(0)}/>
      : !!mode && (formal && serverCanvas.canvas ? (
        mode === 2
          ? <ServerCompare canvas={serverCanvas.canvas} view={serverCompare}
            interpreterRef={serverCompare.interpreterRef} adopt={adoptServer} notice={notice}
            back={() => {serverCompare.setWide(false); setMode(1)}}
            commitCanvas={applyServerCanvas} onRetry={retryServerCompare}/>
          : <ServerPlanner canvas={serverCanvas.canvas} tab={setMode} width={width}
            resize={resize} commitCanvas={applyServerCanvas} notice={notice}
            conversationId={conversationId}
            resumed={!!resumedTripId && resumedTripId === serverCanvas.canvas.planId
              || (serverCanvas.canvas.status === 'DRAFT' && serverCanvas.canvas.revision > 1)}/>
      ) : trip && !querying ? (
        mode === 2
          ? <Compare key={'compare-' + active} c={compare} t={trip} id={active}
            back={() => {compare.expand(false); setMode(1)}} adopt={adopt}/>
          : <Planner key={'planner-' + active} trip={trip} tab={setMode} width={width}
            resize={resize} commit={updateTrip} notice={notice}
            saved={library.items.some(x => x.t === trip)} save={() => storeTrip(trip)}/>
      ) : panel)}
  </>
}
