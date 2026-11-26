import type { BackendField, BackendRoi, EffectiveFieldStatus } from '../types.ts'

export type ResizeHandle = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w'

export interface Viewport {
  scale: number
  ox: number
  oy: number
}

export const clamp = (x: number, a: number, b: number) => Math.max(a, Math.min(b, x))

/**
 * Exact 1-based inclusive source-pixel conversion matching backend core.py / xt_worker.py.
 * World coordinates are pixel edges: [0, nx] x [0, ny].
 */
export function fromPoints(
  a: { x: number; y: number },
  b: { x: number; y: number },
  sizes: [number, number, number]
): [number, number, number, number, number, number] {
  const [nx, ny, nz] = sizes
  const low = (x: number, n: number) => clamp(Math.floor(x + 1e-8) + 1, 1, n)
  const high = (x: number, n: number) => clamp(Math.ceil(x - 1e-8), 1, n)
  const x0 = low(Math.min(a.x, b.x), nx)
  const x1 = high(Math.max(a.x, b.x), nx)
  const y0 = low(Math.min(a.y, b.y), ny)
  const y1 = high(Math.max(a.y, b.y), ny)
  return [x0, Math.max(x0, x1), y0, Math.max(y0, y1), 1, nz]
}

export const toWorld = (x: number, y: number, v: Viewport) => ({
  x: (x - v.ox) / v.scale,
  y: (y - v.oy) / v.scale,
})

export const toScreen = (x: number, y: number, v: Viewport) => ({
  x: x * v.scale + v.ox,
  y: y * v.scale + v.oy,
})

/** Convert 1-based inclusive ROI to 0-based pixel-edge rect */
export const roiRect = (r: [number, number, number, number, number, number]) => ({
  x: r[0] - 1,
  y: r[2] - 1,
  w: r[1] - r[0] + 1,
  h: r[3] - r[2] + 1,
})

export function moveRoi(
  r: [number, number, number, number, number, number],
  dx: number,
  dy: number,
  sizes: [number, number, number]
): [number, number, number, number, number, number] {
  const cx = clamp(Math.round(dx), 1 - r[0], sizes[0] - r[1])
  const cy = clamp(Math.round(dy), 1 - r[2], sizes[1] - r[3])
  return [r[0] + cx, r[1] + cx, r[2] + cy, r[3] + cy, r[4], r[5]]
}

export function resizeRoi(
  r: [number, number, number, number, number, number],
  handle: ResizeHandle,
  p: { x: number; y: number },
  sizes: [number, number, number]
): [number, number, number, number, number, number] {
  const edges = { l: r[0] - 1, r: r[1], t: r[2] - 1, b: r[3] }
  if (handle.includes('w')) edges.l = clamp(p.x, 0, edges.r - 1)
  if (handle.includes('e')) edges.r = clamp(p.x, edges.l + 1, sizes[0])
  if (handle.includes('n')) edges.t = clamp(p.y, 0, edges.b - 1)
  if (handle.includes('s')) edges.b = clamp(p.y, edges.t + 1, sizes[1])
  const next = fromPoints({ x: edges.l, y: edges.t }, { x: edges.r, y: edges.b }, sizes)
  next[4] = r[4]
  next[5] = r[5]
  return next
}

export function roiHandles(
  r: [number, number, number, number, number, number]
): Record<ResizeHandle, [number, number]> {
  const b = roiRect(r)
  const l = b.x
  const t = b.y
  const rr = l + b.w
  const bb = t + b.h
  const cx = (l + rr) / 2
  const cy = (t + bb) / 2
  return {
    nw: [l, t],
    n: [cx, t],
    ne: [rr, t],
    e: [rr, cy],
    se: [rr, bb],
    s: [cx, bb],
    sw: [l, bb],
    w: [l, cy],
  }
}

export function validRoi(
  r: number[],
  sizes: [number, number, number]
): r is [number, number, number, number, number, number] {
  return (
    Array.isArray(r) &&
    r.length === 6 &&
    r.every(Number.isInteger) &&
    sizes.every((n, k) => 1 <= r[k * 2] && r[k * 2] <= r[k * 2 + 1] && r[k * 2 + 1] <= n)
  )
}

export function roiWarnings(r: BackendRoi, f: BackendField): string[] {
  const a = r.roi
  const w: string[] = []
  if (a[0] === 1 || a[1] === f.size_xyz[0] || a[2] === 1 || a[3] === f.size_xyz[1]) {
    w.push('框到达 XY 采集边缘，请检查目标是否截断。')
  }
  if (a[4] === 1 || a[5] === f.size_xyz[2]) {
    w.push('范围含 Z 采集边界；目标是否接触边界需逐层判断。')
  }
  for (const other of f.rois) {
    if (other.id === r.id) continue
    const b = other.roi
    if ([0, 1, 2].every((k) => Math.max(a[2 * k], b[2 * k]) <= Math.min(a[2 * k + 1], b[2 * k + 1]))) {
      w.push(`与 ${other.id} 的三维框相交，请复核重复计数。`)
    }
  }
  return w
}

export function keptCount(f: BackendField): number {
  return f.rois.filter((r) => r.decision === 'keep').length
}

export function groupsOf<T>(rows: T[], key: (r: T) => string | undefined, order: string[] = []): [string, T[]][] {
  const m = new Map<string, T[]>()
  for (const r of rows) {
    const k = String(key(r) || '未填写')
    const list = m.get(k) || []
    list.push(r)
    m.set(k, list)
  }
  return [...m.entries()].sort((a, b) => {
    const ai = order.indexOf(a[0])
    const bi = order.indexOf(b[0])
    return (
      (ai < 0 ? order.length : ai) - (bi < 0 ? order.length : bi) ||
      a[0].localeCompare(b[0], 'zh-CN', { numeric: true })
    )
  })
}

export function fieldEffectiveStatus(
  f: BackendField,
  batchStatuses: Map<string, string>
): EffectiveFieldStatus {
  const st = batchStatuses.get(f.path)
  if (
    st &&
    [
      'complete',
      'failed',
      'needs_repair',
      'running',
      'preparing',
      'releasing',
      'verifying',
      'exporting',
      'retrying',
      'queued',
      'stopped',
    ].includes(st)
  ) {
    return st as EffectiveFieldStatus
  }
  if (f.sample_review?.needs_review) return 'needs_review'
  if (f.sample_review?.source_alternative) return 'source_alternative'
  if (f.rois.some((r) => r.decision === 'pending')) return 'pending'
  return f.status
}

export { STATUS_META } from '../constants/statusMeta.ts'
export type { StatusMeta } from '../constants/statusMeta.ts'
