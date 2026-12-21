// 分支画布快照恢复：只恢复快照对应版本的画布视图，不触发任何后端写入。
import type {Trip} from '../planner/model'
import type {CanvasData} from './canvas'
import type {ParsedCanvasSnapshot} from './canvasSnapshot'
import type {Route} from './routes'

export type CanvasSnapshotViewTarget = {
  formal: boolean
  onlyNewer: boolean
  setTrip: (value: Trip | undefined) => void
  setRoute: (value: Route | undefined) => void
  setId: (value: number) => void
  setNum: (value: number) => void
  setMode: (value: number) => void
  notice: (message: string) => void
  maxRevision: (planId: string) => number
  restore: (canvas: CanvasData | null | undefined) => void
}

export function buildBranchCanvasSnapshot(
  trip: Trip | undefined,
  route: Route | undefined,
  id: number,
  num: number,
  mode: number,
  server: {serverCanvas: CanvasData | null; serverRevision: number},
): Record<string, unknown> {
  return {
    trip: trip ?? null,
    route: route ?? null,
    id,
    num,
    mode,
    ...server,
  }
}

export function applyCanvasSnapshotView(
  snapshot: ParsedCanvasSnapshot,
  target: CanvasSnapshotViewTarget,
): void {
  if ('trip' in snapshot) target.setTrip(snapshot.trip ?? undefined)
  if ('route' in snapshot) target.setRoute(snapshot.route ?? undefined)
  if (snapshot.id !== undefined) target.setId(snapshot.id)
  if (snapshot.num !== undefined) target.setNum(snapshot.num)
  if (snapshot.mode !== undefined) target.setMode(snapshot.mode)
  if (!target.formal || !('serverCanvas' in snapshot)) return
  const canvas = snapshot.serverCanvas
  if (
    !target.onlyNewer ||
    (canvas !== null &&
      canvas !== undefined &&
      canvas.revision > target.maxRevision(canvas.planId))
  ) {
    target.restore(canvas)
  }
}
