import React, { useEffect, useRef, useState } from 'react'
import { Loader2, Image as ImageIcon, AlertCircle } from 'lucide-react'
import type { BackendField, BackendMethod, BackendRoi, CanvasTool, DisplayMode } from '../types'
import {
  clamp,
  fromPoints,
  moveRoi,
  resizeRoi,
  roiHandles,
  roiRect,
  toScreen,
  toWorld,
  type ResizeHandle,
  type Viewport,
} from '../utils/roiMath'
import { buildCanvasViewKey, canCommitCanvasDrag, canInteractWithCanvas } from '../utils/canvasGuard'

export interface ScreenRect {
  left: number
  top: number
  width: number
  height: number
  containerWidth: number
  containerHeight: number
}

interface FluorescenceCanvasProps {
  field: BackendField
  method: BackendMethod
  globalZ: [number, number]
  tool: CanvasTool
  displayMode: DisplayMode
  isMip: boolean
  zSlice: number
  gainTarget: number
  gainCell: number
  brightness: number
  selectedRoiId: string | null
  onSelectRoi: (id: string | null) => void
  onCreateRoi: (roi: [number, number, number, number, number, number]) => void
  onCommitRoi: (id: string, roi: [number, number, number, number, number, number]) => void
  onSelectedRoiRect?: (rect: ScreenRect | null) => void
  onZoomReadout?: (scale: number) => void
  onPreparePreview: () => void
  preparingPreview: boolean
  previewVersion: number
  zoomAction?: { seq: number; factor?: number; fit?: boolean }
}

const imageCache = new Map<string, Promise<HTMLImageElement>>()

function readImage(src: string): Promise<HTMLImageElement> {
  if (!imageCache.has(src)) {
    imageCache.set(
      src,
      new Promise((resolve, reject) => {
        const im = new Image()
        im.onload = () => resolve(im)
        im.onerror = () => {
          imageCache.delete(src)
          reject(new Error('浏览图加载失败，请点击重新生成'))
        }
        im.src = src
      })
    )
    if (imageCache.size > 32) {
      const firstKey = imageCache.keys().next().value
      if (firstKey) imageCache.delete(firstKey)
    }
  }
  return imageCache.get(src)!
}

function lutFor(brightness: number, gain: number): Uint8Array {
  const lut = new Uint8Array(256)
  const b = brightness * gain
  for (let n = 0; n < 256; n++) {
    lut[n] = Math.min(255, Math.round(Math.pow(n / 255, 0.65) * 255 * b))
  }
  return lut
}

const HANDLE_CURSORS: Record<ResizeHandle, string> = {
  nw: 'nwse-resize',
  se: 'nwse-resize',
  ne: 'nesw-resize',
  sw: 'nesw-resize',
  n: 'ns-resize',
  s: 'ns-resize',
  e: 'ew-resize',
  w: 'ew-resize',
}

export const FluorescenceCanvas: React.FC<FluorescenceCanvasProps> = ({
  field,
  method,
  globalZ,
  tool,
  displayMode,
  isMip,
  zSlice,
  gainTarget,
  gainCell,
  brightness,
  selectedRoiId,
  onSelectRoi,
  onCreateRoi,
  onCommitRoi,
  onSelectedRoiRect,
  onZoomReadout,
  onPreparePreview,
  preparingPreview,
  previewVersion,
  zoomAction,
}) => {
  const hostRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const minimapRef = useRef<HTMLCanvasElement>(null)
  const compositeRef = useRef<HTMLCanvasElement | null>(null)
  const imageDataRef = useRef<ImageData | null>(null)
  const rawChannelsRef = useRef<{
    fieldId: string
    viewKey: string
    w: number
    h: number
    target: Uint8Array | null
    cell: Uint8Array | null
  } | null>(null)
  const [rawTick, setRawTick] = useState(0)
  const epochRef = useRef(0)
  const [imgW, imgH, imgZ] = field.size_xyz
  const clampedLayer = clamp(zSlice, 1, imgZ)
  const activeViewKey = buildCanvasViewKey({
    fieldId: field.id,
    displayMode,
    isMip,
    zSlice: clampedLayer,
    targetChannel: method.roles.target.channel,
    cellChannel: method.roles.cell.channel,
    previewVersion,
  })
  const activeFieldIdRef = useRef(field.id)
  activeFieldIdRef.current = field.id
  const activeViewKeyRef = useRef(activeViewKey)
  activeViewKeyRef.current = activeViewKey
  const loadedFieldIdRef = useRef<string | null>(null)
  const [loadedFieldId, setLoadedFieldId] = useState<string | null>(null)
  const loadedViewKeyRef = useRef<string | null>(null)

  const [viewport, setViewport] = useState<Viewport>({ scale: 0.65, ox: 40, oy: 40 })
  const [compositeTick, setCompositeTick] = useState(0)
  const [compositeError, setCompositeError] = useState<string | null>(null)
  const [loadingComposite, setLoadingComposite] = useState(false)
  const [cursorInfo, setCursorInfo] = useState<string>('')
  const [hoverCursor, setHoverCursor] = useState<string | null>(null)
  const [spaceDown, setSpaceDown] = useState(false)
  const [resizeTick, setResizeTick] = useState(0)
  const [showMinimap, setShowMinimap] = useState(false)

  const [draftRoi, setDraftRoi] = useState<[number, number, number, number, number, number] | null>(null)
  const draftRoiRef = useRef<[number, number, number, number, number, number] | null>(null)
  const [liveEdit, setLiveEdit] = useState<{
    id: string
    roi: [number, number, number, number, number, number]
  } | null>(null)
  const liveEditRef = useRef<{
    id: string
    roi: [number, number, number, number, number, number]
  } | null>(null)

  const dragRef = useRef<
    | null
    | { kind: 'pan'; startScreen: { x: number; y: number }; origVp: Viewport }
    | { kind: 'new'; fieldId: string; viewKey: string; startWorld: { x: number; y: number }; startScreen: { x: number; y: number } }
    | {
        kind: 'move' | ResizeHandle
        fieldId: string
        viewKey: string
        roiId: string
        startWorld: { x: number; y: number }
        original: [number, number, number, number, number, number]
      }
  >(null)
  const miniDragRef = useRef(false)

  const fitToHost = () => {
    const host = hostRef.current
    if (!host) return
    const w = host.clientWidth
    const h = host.clientHeight
    if (w < 40 || h < 40) return
    const scale = Math.max(0.03, Math.min((w - 110) / imgW, (h - 140) / imgH))
    const ox = (w - imgW * scale) / 2
    const oy = (h - imgH * scale) / 2
    setViewport({ scale, ox, oy })
  }

  // Fit on field change or explicit fit/zoom actions
  useEffect(() => {
    fitToHost()
  }, [field.id, imgW, imgH])

  useEffect(() => {
    if (!zoomAction || zoomAction.seq === 0) return
    if (zoomAction.fit) {
      fitToHost()
    } else if (zoomAction.factor) {
      const host = hostRef.current
      if (!host) return
      const cx = host.clientWidth / 2
      const cy = host.clientHeight / 2
      setViewport((vp) => {
        const p = toWorld(cx, cy, vp)
        const scale = clamp(vp.scale * zoomAction.factor!, 0.03, 20)
        return { scale, ox: cx - p.x * scale, oy: cy - p.y * scale }
      })
    }
  }, [zoomAction?.seq])

  useEffect(() => {
    onZoomReadout?.(viewport.scale)
  }, [viewport.scale, onZoomReadout])

  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const ro = new ResizeObserver(() => setResizeTick((t) => t + 1))
    ro.observe(host)
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      if (
        e.code === 'Space' &&
        document.activeElement?.tagName !== 'INPUT' &&
        document.activeElement?.tagName !== 'TEXTAREA' &&
        document.activeElement?.tagName !== 'SELECT'
      ) {
        setSpaceDown(true)
      }
    }
    const up = (e: KeyboardEvent) => {
      if (e.code === 'Space') setSpaceDown(false)
    }
    const onBlur = () => setSpaceDown(false)
    window.addEventListener('keydown', down)
    window.addEventListener('keyup', up)
    window.addEventListener('blur', onBlur)
    return () => {
      window.removeEventListener('keydown', down)
      window.removeEventListener('keyup', up)
      window.removeEventListener('blur', onBlur)
    }
  }, [])

  // Native non-passive wheel listener so Ctrl+Wheel / zoom never triggers passive preventDefault warning
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const rect = host.getBoundingClientRect()
      const p = { x: e.clientX - rect.left, y: e.clientY - rect.top }
      const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15
      setViewport((vp) => {
        const world = toWorld(p.x, p.y, vp)
        const scale = clamp(vp.scale * factor, 0.03, 20)
        return { scale, ox: p.x - world.x * scale, oy: p.y - world.y * scale }
      })
    }
    host.addEventListener('wheel', onWheel, { passive: false })
    return () => host.removeEventListener('wheel', onWheel)
  }, [])

  // Clear cache when previewVersion increments (after maintenance cache reset)
  useEffect(() => {
    if (previewVersion > 0) {
      imageCache.clear()
    }
  }, [previewVersion])

  // Load & composite REAL fluorescence grayscale PNG previews from /previews/{field.id}/c{ch}_{mip|zN}.png
  // Effect 1: Decode preview PNGs into single-channel Uint8Array buffers ONLY when field/channel/Z/mode changes
  useEffect(() => {
    const token = ++epochRef.current
    const targetFieldId = field.id
    const targetViewKey = activeViewKey
    setCompositeError(null)

    if (loadedViewKeyRef.current !== targetViewKey) {
      loadedViewKeyRef.current = null
      if (dragRef.current && dragRef.current.kind !== 'pan') {
        dragRef.current = null
      }
      draftRoiRef.current = null
      liveEditRef.current = null
      setDraftRoi(null)
      setLiveEdit(null)
    }

    if (loadedFieldIdRef.current !== targetFieldId) {
      loadedFieldIdRef.current = null
      setLoadedFieldId(null)
      rawChannelsRef.current = null
      compositeRef.current = null
      dragRef.current = null
      setCompositeTick((t) => t + 1)
    }

    if (!field.preview_ready) {
      loadedFieldIdRef.current = null
      loadedViewKeyRef.current = null
      setLoadedFieldId(null)
      rawChannelsRef.current = null
      compositeRef.current = null
      setLoadingComposite(false)
      setRawTick((t) => t + 1)
      setCompositeTick((t) => t + 1)
      return
    }

    const roles = method.roles
    const useTarget = displayMode !== 'cell'
    const useCell = displayMode !== 'target'
    const chCount = field.channels?.length || 0
    if (
      (useTarget && roles.target.channel > chCount) ||
      (useCell && roles.cell.channel > chCount)
    ) {
      loadedFieldIdRef.current = null
      loadedViewKeyRef.current = null
      setLoadedFieldId(null)
      rawChannelsRef.current = null
      compositeRef.current = null
      setLoadingComposite(false)
      setCompositeError('当前方案通道超出图像通道数，请在“分析方案”页调整通道映射')
      setCompositeTick((t) => t + 1)
      return
    }

    const suffix = isMip ? 'mip' : `z${clampedLayer}`
    const ver = previewVersion ? `?v=${previewVersion}` : ''
    const urlFor = (ch: number) => `/previews/${encodeURIComponent(targetFieldId)}/c${ch}_${suffix}.png${ver}`

    setLoadingComposite(true)
    Promise.all([
      useTarget ? readImage(urlFor(roles.target.channel)) : Promise.resolve(null),
      useCell ? readImage(urlFor(roles.cell.channel)) : Promise.resolve(null),
    ])
      .then(([imgT, imgC]) => {
        if (
          token !== epochRef.current ||
          targetFieldId !== activeFieldIdRef.current ||
          targetViewKey !== activeViewKeyRef.current
        ) {
          return
        }
        const scratch = document.createElement('canvas')
        scratch.width = imgW
        scratch.height = imgH
        const c = scratch.getContext('2d', { willReadFrequently: true })
        if (!c) return

        const extractGray = (im: HTMLImageElement | null): Uint8Array | null => {
          if (!im) return null
          c.clearRect(0, 0, imgW, imgH)
          c.drawImage(im, 0, 0, imgW, imgH)
          const rgba = c.getImageData(0, 0, imgW, imgH).data
          const gray = new Uint8Array(imgW * imgH)
          for (let p = 0, i = 0; p < gray.length; p++, i += 4) {
            gray[p] = rgba[i]
          }
          return gray
        }

        rawChannelsRef.current = {
          fieldId: targetFieldId,
          viewKey: targetViewKey,
          w: imgW,
          h: imgH,
          target: extractGray(imgT),
          cell: extractGray(imgC),
        }
        setLoadingComposite(false)
        setRawTick((t) => t + 1)
      })
      .catch((err: unknown) => {
        if (token !== epochRef.current) return
        loadedFieldIdRef.current = null
        loadedViewKeyRef.current = null
        setLoadedFieldId(null)
        rawChannelsRef.current = null
        compositeRef.current = null
        setLoadingComposite(false)
        setCompositeError(err instanceof Error ? err.message : '浏览图加载失败')
        setCompositeTick((t) => t + 1)
      })
    return () => {
      epochRef.current += 1
    }
  }, [
    field.id,
    field.preview_ready,
    field.channels?.length,
    imgW,
    imgH,
    imgZ,
    method.roles.target.channel,
    method.roles.cell.channel,
    displayMode,
    isMip,
    clampedLayer,
    previewVersion,
    activeViewKey,
  ])

  // Effect 2: Fast 60fps LUT pseudocolor compositing from cached Uint8Arrays via Uint32Array packing + rAF
  useEffect(() => {
    const raw = rawChannelsRef.current
    if (!raw || raw.fieldId !== activeFieldIdRef.current || raw.viewKey !== activeViewKeyRef.current) return
    const rafId = requestAnimationFrame(() => {
      if (raw.fieldId !== activeFieldIdRef.current || raw.viewKey !== activeViewKeyRef.current) return
      let work = compositeRef.current
      if (!work || work.width !== raw.w || work.height !== raw.h) {
        work = document.createElement('canvas')
        work.width = raw.w
        work.height = raw.h
        compositeRef.current = work
      }
      const c = work.getContext('2d')
      if (!c) return
      let out = imageDataRef.current
      if (!out || out.width !== raw.w || out.height !== raw.h) {
        out = c.createImageData(raw.w, raw.h)
        imageDataRef.current = out
      }
      const buf32 = new Uint32Array(out.data.buffer)
      const lt = lutFor(brightness, gainTarget)
      const lc = lutFor(brightness, gainCell)
      const T = raw.target
      const C = raw.cell
      const len = buf32.length
      // Target (MOAB2) -> green; Cell (IBA1) -> magenta; overlap -> white (little-endian ABGR)
      if (T && C) {
        for (let i = 0; i < len; i++) {
          const m = lc[C[i]]
          const t = lt[T[i]]
          const b = (m * 236) >> 8
          buf32[i] = 0xff000000 | (b << 16) | (t << 8) | m
        }
      } else if (T) {
        for (let i = 0; i < len; i++) {
          buf32[i] = 0xff000000 | (lt[T[i]] << 8)
        }
      } else if (C) {
        for (let i = 0; i < len; i++) {
          const m = lc[C[i]]
          const b = (m * 236) >> 8
          buf32[i] = 0xff000000 | (b << 16) | m
        }
      } else {
        buf32.fill(0xff000000)
      }
      c.putImageData(out, 0, 0)
      loadedFieldIdRef.current = raw.fieldId
      loadedViewKeyRef.current = raw.viewKey
      setLoadedFieldId(raw.fieldId)
      setCompositeTick((t) => t + 1)
    })
    return () => cancelAnimationFrame(rafId)
  }, [rawTick, gainTarget, gainCell, brightness])

  // Render main canvas + minimap + report selected ROI screen rect
  useEffect(() => {
    const canvas = canvasRef.current
    const host = hostRef.current
    if (!canvas || !host) return

    const dpr = window.devicePixelRatio || 1
    const w = host.clientWidth
    const h = host.clientHeight
    if (w < 20 || h < 20) return
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr)
      canvas.height = Math.round(h * dpr)
    }
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    ctx.fillStyle = '#06080d'
    ctx.fillRect(0, 0, w, h)

    // Subtle darkroom dot grid
    ctx.fillStyle = 'rgba(255, 255, 255, 0.04)'
    const step = 36
    const gx0 = ((viewport.ox % step) + step) % step
    const gy0 = ((viewport.oy % step) + step) % step
    for (let x = gx0; x < w; x += step) {
      for (let y = gy0; y < h; y += step) {
        ctx.fillRect(x, y, 1, 1)
      }
    }

    const comp = loadedFieldIdRef.current === field.id ? compositeRef.current : null
    ctx.save()
    ctx.translate(viewport.ox, viewport.oy)
    ctx.scale(viewport.scale, viewport.scale)
    ctx.imageSmoothingEnabled = viewport.scale < 1
    if (comp) {
      ctx.drawImage(comp, 0, 0)
    } else {
      ctx.fillStyle = '#0b1017'
      ctx.fillRect(0, 0, imgW, imgH)
    }
    ctx.restore()

    // Image border
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.14)'
    ctx.lineWidth = 1
    ctx.strokeRect(
      viewport.ox - 0.5,
      viewport.oy - 0.5,
      imgW * viewport.scale + 1,
      imgH * viewport.scale + 1
    )

    // High-magnification pixel grid (>= 10x)
    if (comp && viewport.scale >= 10) {
      const a = toWorld(0, 0, viewport)
      const b = toWorld(w, h, viewport)
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.07)'
      ctx.beginPath()
      for (let x = Math.max(0, Math.floor(a.x)); x <= Math.min(imgW, Math.ceil(b.x)); x++) {
        const sx = toScreen(x, 0, viewport).x
        ctx.moveTo(sx + 0.5, 0)
        ctx.lineTo(sx + 0.5, h)
      }
      for (let y = Math.max(0, Math.floor(a.y)); y <= Math.min(imgH, Math.ceil(b.y)); y++) {
        const sy = toScreen(0, y, viewport).y
        ctx.moveTo(0, sy + 0.5)
        ctx.lineTo(w, sy + 0.5)
      }
      ctx.stroke()
    }

    let activeScreenRect: ScreenRect | null = null

    const paintBox = (
      coords: [number, number, number, number, number, number],
      opts: { label: string; selected: boolean; kept: boolean; draft?: boolean }
    ) => {
      const bx = roiRect(coords)
      const p = toScreen(bx.x, bx.y, viewport)
      const ww = bx.w * viewport.scale
      const hh = bx.h * viewport.scale
      const outside = !opts.draft && !isMip && (zSlice < coords[4] || zSlice > coords[5])

      if (opts.selected && !opts.draft) {
        activeScreenRect = {
          left: p.x,
          top: p.y,
          width: ww,
          height: hh,
          containerWidth: w,
          containerHeight: h,
        }
      }

      const color = opts.draft
        ? '#38bdf8'
        : opts.selected
        ? '#facc15'
        : opts.kept
        ? '#34d399'
        : '#60a5fa'

      ctx.save()
      ctx.globalAlpha = outside ? 0.35 : 1
      ctx.fillStyle = opts.selected
        ? 'rgba(250, 204, 21, 0.08)'
        : opts.draft
        ? 'rgba(56, 189, 248, 0.12)'
        : opts.kept
        ? 'rgba(52, 211, 153, 0.05)'
        : 'rgba(96, 165, 250, 0.06)'
      ctx.fillRect(p.x, p.y, ww, hh)

      ctx.strokeStyle = 'rgba(0, 0, 0, 0.58)'
      ctx.lineWidth = opts.selected ? 3.4 : 2.5
      ctx.setLineDash([])
      ctx.strokeRect(p.x, p.y, ww, hh)

      ctx.strokeStyle = color
      ctx.lineWidth = opts.selected ? 1.9 : 1.4
      ctx.setLineDash(outside || !opts.kept || opts.draft ? [5, 4] : [])
      ctx.strokeRect(p.x, p.y, ww, hh)
      ctx.setLineDash([])

      if (!opts.selected || opts.draft) {
        ctx.font = '600 10.5px ui-monospace, SFMono-Regular, Menlo, monospace'
        const tw = ctx.measureText(opts.label).width + 10
        const ty = p.y - 20 < 4 ? p.y + 4 : p.y - 20
        ctx.fillStyle = color
        ctx.beginPath()
        ctx.roundRect(p.x, ty, tw, 17, 4)
        ctx.fill()
        ctx.fillStyle = '#05070b'
        ctx.fillText(opts.label, p.x + 5, ty + 12)
      }

      if (opts.selected && !opts.draft) {
        for (const [hx, hy] of Object.values(roiHandles(coords))) {
          const q = toScreen(hx, hy, viewport)
          ctx.fillStyle = '#090b0f'
          ctx.fillRect(q.x - 5, q.y - 5, 10, 10)
          ctx.fillStyle = '#facc15'
          ctx.fillRect(q.x - 3.5, q.y - 3.5, 7, 7)
        }
      }
      ctx.restore()
    }

    for (const r of field.rois) {
      const effectiveCoords = liveEdit && liveEdit.id === r.id ? liveEdit.roi : r.roi
      paintBox(effectiveCoords, {
        label: r.id + (r.decision === 'keep' ? '' : ' · 待确认'),
        selected: r.id === selectedRoiId,
        kept: r.decision === 'keep',
      })
    }

    if (draftRoi) {
      const bx = roiRect(draftRoi)
      paintBox(draftRoi, {
        label: `新 ROI · ${bx.w}×${bx.h}px`,
        selected: false,
        kept: false,
        draft: true,
      })
    }

    // Calibrated 20 µm scale bar (bottom-left)
    const spacingX = field.spacing_xyz_um?.[0] || 0.2
    const barPx = (20 / spacingX) * viewport.scale
    if (comp && barPx > 18 && barPx < w * 0.45) {
      const bx = 20
      const by = h - 22
      ctx.fillStyle = 'rgba(7, 10, 14, 0.72)'
      ctx.beginPath()
      ctx.roundRect(bx - 7, by - 19, barPx + 14, 28, 6)
      ctx.fill()
      ctx.fillStyle = '#e6edf3'
      ctx.fillRect(bx, by, barPx, 2.5)
      ctx.font = '500 10.5px ui-monospace, SFMono-Regular, Menlo, monospace'
      ctx.fillText('20 µm', bx, by - 6)
    }

    // Minimap when zoomed into a sub-region
    const worldA = toWorld(0, 0, viewport)
    const worldB = toWorld(w, h, viewport)
    const wholeVisible = worldA.x <= 0 && worldA.y <= 0 && worldB.x >= imgW && worldB.y >= imgH
    const shouldShowMini = Boolean(comp && !wholeVisible)
    setShowMinimap(shouldShowMini)
    if (shouldShowMini && minimapRef.current && comp) {
      const mm = minimapRef.current
      const W = 148
      const H = Math.max(48, Math.round((W * imgH) / imgW))
      const k = W / imgW
      if (mm.width !== Math.round(W * dpr) || mm.height !== Math.round(H * dpr)) {
        mm.width = Math.round(W * dpr)
        mm.height = Math.round(H * dpr)
        mm.style.width = `${W}px`
        mm.style.height = `${H}px`
      }
      const m = mm.getContext('2d')
      if (m) {
        m.setTransform(dpr, 0, 0, dpr, 0, 0)
        m.imageSmoothingEnabled = true
        m.drawImage(comp, 0, 0, W, H)
        for (const r of field.rois) {
          const coords = liveEdit && liveEdit.id === r.id ? liveEdit.roi : r.roi
          const bx = roiRect(coords)
          m.strokeStyle = r.id === selectedRoiId ? '#facc15' : r.decision === 'keep' ? '#34d399' : '#60a5fa'
          m.lineWidth = 1
          m.strokeRect(bx.x * k, bx.y * k, bx.w * k, bx.h * k)
        }
        m.fillStyle = 'rgba(0,0,0,0.48)'
        const x0 = Math.max(0, worldA.x) * k
        const y0 = Math.max(0, worldA.y) * k
        const x1 = Math.min(imgW, worldB.x) * k
        const y1 = Math.min(imgH, worldB.y) * k
        m.fillRect(0, 0, W, y0)
        m.fillRect(0, y1, W, H - y1)
        m.fillRect(0, y0, x0, y1 - y0)
        m.fillRect(x1, y0, W - x1, y1 - y0)
        m.strokeStyle = '#ffffff'
        m.lineWidth = 1.2
        m.strokeRect(x0 + 0.5, y0 + 0.5, Math.max(2, x1 - x0 - 1), Math.max(2, y1 - y0 - 1))
      }
    }

    onSelectedRoiRect?.(activeScreenRect)
  }, [
    field,
    viewport,
    selectedRoiId,
    draftRoi,
    liveEdit,
    isMip,
    zSlice,
    compositeTick,
    resizeTick,
  ])

  const localPoint = (e: React.PointerEvent | React.WheelEvent) => {
    const b = hostRef.current!.getBoundingClientRect()
    return { x: e.clientX - b.left, y: e.clientY - b.top }
  }

  const hitTest = (p: { x: number; y: number }): { r: BackendRoi; handle: 'move' | ResizeHandle } | null => {
    const sel = field.rois.find((r) => r.id === selectedRoiId)
    if (sel) {
      for (const [name, xy] of Object.entries(roiHandles(sel.roi))) {
        const q = toScreen(xy[0], xy[1], viewport)
        if (Math.hypot(q.x - p.x, q.y - p.y) <= 9) {
          return { r: sel, handle: name as ResizeHandle }
        }
      }
    }
    const world = toWorld(p.x, p.y, viewport)
    for (const r of [...field.rois].reverse()) {
      const b = roiRect(r.roi)
      if (world.x >= b.x && world.x <= b.x + b.w && world.y >= b.y && world.y <= b.y + b.h) {
        return { r, handle: 'move' }
      }
    }
    return null
  }

  const handlePointerDown = (e: React.PointerEvent<HTMLCanvasElement>) => {
    if (
      !canInteractWithCanvas({
        previewReady: field.preview_ready,
        loadingComposite,
        hasComposite: Boolean(compositeRef.current),
        loadedFieldId: loadedFieldIdRef.current,
        activeFieldId: field.id,
        loadedViewKey: loadedViewKeyRef.current,
        activeViewKey,
      })
    ) {
      return
    }
    if (e.button !== 0 && e.button !== 1) return
    const p = localPoint(e)
    const world = toWorld(p.x, p.y, viewport)
    e.currentTarget.setPointerCapture(e.pointerId)

    if (tool === 'pan' || e.shiftKey || spaceDown || e.button === 1) {
      e.preventDefault()
      dragRef.current = { kind: 'pan', startScreen: p, origVp: { ...viewport } }
      return
    }

    if (tool === 'select') {
      const found = hitTest(p)
      if (!found) {
        onSelectRoi(null)
        return
      }
      onSelectRoi(found.r.id)
      dragRef.current = {
        kind: found.handle,
        fieldId: field.id,
        viewKey: activeViewKey,
        roiId: found.r.id,
        startWorld: world,
        original: [...found.r.roi],
      }
      return
    }

    if (world.x < 0 || world.y < 0 || world.x >= imgW || world.y >= imgH) return
    dragRef.current = {
      kind: 'new',
      fieldId: field.id,
      viewKey: activeViewKey,
      startWorld: world,
      startScreen: p,
    }
  }

  const handlePointerMove = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const p = localPoint(e)
    const world = toWorld(p.x, p.y, viewport)
    const inside = world.x >= 0 && world.y >= 0 && world.x < imgW && world.y < imgH
    if (inside) {
      const px = Math.floor(world.x) + 1
      const py = Math.floor(world.y) + 1
      const sx = field.spacing_xyz_um?.[0] || 0.2
      const sy = field.spacing_xyz_um?.[1] || 0.2
      setCursorInfo(
        `X:${px} Y:${py} px · ${((px - 0.5) * sx).toFixed(1)}, ${((py - 0.5) * sy).toFixed(1)} µm`
      )
    } else {
      setCursorInfo('')
    }

    const drag = dragRef.current
    if (!drag) {
      if (tool === 'select' && !spaceDown && loadedFieldIdRef.current === field.id && !loadingComposite) {
        const h = hitTest(p)
        setHoverCursor(h ? (h.handle === 'move' ? 'move' : HANDLE_CURSORS[h.handle]) : null)
      } else {
        setHoverCursor(null)
      }
      return
    }

    if (drag.kind === 'pan') {
      setViewport({
        scale: drag.origVp.scale,
        ox: drag.origVp.ox + p.x - drag.startScreen.x,
        oy: drag.origVp.oy + p.y - drag.startScreen.y,
      })
      return
    }

    if (
      !canCommitCanvasDrag({
        dragFieldId: drag.fieldId,
        activeFieldId: activeFieldIdRef.current,
        loadedFieldId: loadedFieldIdRef.current,
        loadingComposite,
        dragViewKey: drag.viewKey,
        activeViewKey: activeViewKeyRef.current,
        loadedViewKey: loadedViewKeyRef.current,
      })
    ) {
      dragRef.current = null
      draftRoiRef.current = null
      liveEditRef.current = null
      setDraftRoi(null)
      setLiveEdit(null)
      return
    }

    if (drag.kind === 'new') {
      if (Math.hypot(p.x - drag.startScreen.x, p.y - drag.startScreen.y) < 3) return
      const next = fromPoints(drag.startWorld, world, field.size_xyz)
      next[4] = clamp(globalZ[0], 1, imgZ)
      next[5] = clamp(globalZ[1], next[4], imgZ)
      draftRoiRef.current = next
      setDraftRoi(next)
      return
    }

    const next =
      drag.kind === 'move'
        ? moveRoi(drag.original, world.x - drag.startWorld.x, world.y - drag.startWorld.y, field.size_xyz)
        : resizeRoi(drag.original, drag.kind, world, field.size_xyz)
    next[4] = clamp(globalZ[0], 1, imgZ)
    next[5] = clamp(globalZ[1], next[4], imgZ)
    const editVal = { id: drag.roiId, roi: next }
    liveEditRef.current = editVal
    setLiveEdit(editVal)
  }

  const endPointer = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current
    dragRef.current = null
    if (!drag) return

    if (e.type === 'pointercancel') {
      draftRoiRef.current = null
      liveEditRef.current = null
      setDraftRoi(null)
      setLiveEdit(null)
      return
    }

    if (drag.kind === 'pan') return

    if (
      !canCommitCanvasDrag({
        dragFieldId: drag.fieldId,
        activeFieldId: activeFieldIdRef.current,
        loadedFieldId: loadedFieldIdRef.current,
        loadingComposite,
        dragViewKey: drag.viewKey,
        activeViewKey: activeViewKeyRef.current,
        loadedViewKey: loadedViewKeyRef.current,
      })
    ) {
      draftRoiRef.current = null
      liveEditRef.current = null
      setDraftRoi(null)
      setLiveEdit(null)
      return
    }

    if (drag.kind === 'new') {
      const committed = draftRoiRef.current
      draftRoiRef.current = null
      if (committed && committed[1] - committed[0] >= 3 && committed[3] - committed[2] >= 3) {
        onCreateRoi(committed)
      }
      setDraftRoi(null)
    } else {
      const committed = liveEditRef.current
      liveEditRef.current = null
      if (committed && JSON.stringify(committed.roi) !== JSON.stringify(drag.original)) {
        onCommitRoi(committed.id, committed.roi)
      }
      setLiveEdit(null)
    }
  }

  const centerOnMinimap = (e: React.PointerEvent<HTMLCanvasElement>) => {
    const mm = minimapRef.current
    const host = hostRef.current
    if (!mm || !host) return
    const b = mm.getBoundingClientRect()
    const wx = ((e.clientX - b.left) / b.width) * imgW
    const wy = ((e.clientY - b.top) / b.height) * imgH
    setViewport((vp) => ({
      ...vp,
      ox: host.clientWidth / 2 - wx * vp.scale,
      oy: host.clientHeight / 2 - wy * vp.scale,
    }))
  }

  const cursorStyle =
    spaceDown || tool === 'pan'
      ? 'grab'
      : hoverCursor
      ? hoverCursor
      : tool === 'draw'
      ? 'crosshair'
      : 'default'

  return (
    <div
      ref={hostRef}
      className="relative flex-1 w-full h-full overflow-hidden select-none"
      style={{ background: '#06080d', cursor: cursorStyle }}
    >
      <canvas
        ref={canvasRef}
        className="w-full h-full block"
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={endPointer}
        onPointerCancel={endPointer}
        onPointerLeave={() => {
          if (!dragRef.current) setCursorInfo('')
        }}
        onAuxClick={(e) => e.preventDefault()}
      />

      {/* Preview not prepared / loading / error overlay */}
      {(!field.preview_ready || loadingComposite || compositeError || loadedFieldId !== field.id) && (
        <div className="pointer-events-auto absolute inset-0 flex items-center justify-center z-10 p-6">
          <div
            className="pointer-events-auto max-w-sm w-full p-5 rounded-2xl text-center space-y-3"
            style={{
              background: 'rgba(15, 19, 28, 0.9)',
              backdropFilter: 'blur(14px)',
              border: '1px solid rgba(255,255,255,0.12)',
              color: '#e2e8f0',
            }}
          >
            {preparingPreview || loadingComposite || (field.preview_ready && !compositeError && loadedFieldId !== field.id) ? (
              <>
                <Loader2 className="w-7 h-7 animate-spin text-sky-400 mx-auto" />
                <div className="text-[13px] font-medium">
                  {preparingPreview ? '正在按需生成多通道浏览图（原图只读）…' : '正在合成通道预览…'}
                </div>
              </>
            ) : compositeError ? (
              <>
                <AlertCircle className="w-7 h-7 text-amber-400 mx-auto" />
                <div className="text-[13px] font-medium text-amber-300">{compositeError}</div>
                <button
                  onClick={onPreparePreview}
                  className="px-4 h-8 rounded-lg bg-indigo-500 hover:bg-indigo-400 text-white text-[12px] font-medium"
                >
                  重新生成浏览图
                </button>
              </>
            ) : (
              <>
                <ImageIcon className="w-7 h-7 text-sky-400 mx-auto" />
                <div className="text-[13.5px] font-semibold">该视野尚未生成浏览图</div>
                <p className="text-[11.5px] text-slate-400">
                  仅生成只读显示缓存，不改写原图通道强度。
                </p>
                <button
                  onClick={onPreparePreview}
                  className="px-4 h-8 rounded-lg bg-indigo-500 hover:bg-indigo-400 text-white text-[12px] font-medium"
                >
                  生成浏览图
                </button>
              </>
            )}
          </div>
        </div>
      )}

      {/* Zoomed-in Minimap (bottom-right above telemetry bar) */}
      <canvas
        ref={minimapRef}
        hidden={!showMinimap}
        onPointerDown={(e) => {
          miniDragRef.current = true
          e.currentTarget.setPointerCapture(e.pointerId)
          centerOnMinimap(e)
        }}
        onPointerMove={(e) => {
          if (miniDragRef.current) centerOnMinimap(e)
        }}
        onPointerUp={() => {
          miniDragRef.current = false
        }}
        onPointerCancel={() => {
          miniDragRef.current = false
        }}
        className="absolute bottom-14 right-4 z-10 rounded-lg border border-white/20 shadow-xl cursor-crosshair"
      />

      {/* Bottom-right live optical coordinate readout */}
      <div className="pointer-events-none absolute bottom-3.5 right-4 flex items-center gap-2 z-10">
        {cursorInfo && (
          <span
            className="px-2 py-0.5 rounded-md text-[10.5px] font-mono-num"
            style={{
              background: 'rgba(15, 19, 28, 0.84)',
              color: '#94a3b8',
              border: '1px solid rgba(255,255,255,0.1)',
            }}
          >
            {cursorInfo}
          </span>
        )}
      </div>
    </div>
  )
}
