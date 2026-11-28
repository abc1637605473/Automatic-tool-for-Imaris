import React, { useEffect, useMemo, useState } from 'react'
import {
  Search,
  FolderPlus,
  SkipForward,
  SquareDashedMousePointer,
  MousePointer2,
  Hand,
  ZoomIn,
  ZoomOut,
  Maximize2,
  Layers,
  Trash2,
  Check,
  PanelLeft,
  PanelRight,
  RotateCcw,
  ChevronDown,
  ChevronRight as ChevronRightSm,
  EyeOff,
  Eye,
  MessageSquare,
  X,
  AlertTriangle,
  Undo2,
  ChevronLeft,
  ChevronRight,
  Star,
} from 'lucide-react'
import type {
  BackendDeletedBatch,
  BackendField,
  BackendMethod,
  BackendRoi,
  BackendSample,
  CanvasTool,
  DisplayMode,
  OrgMode,
} from '../types'
import {
  fieldEffectiveStatus,
  groupsOf,
  keptCount,
  roiRect,
  roiWarnings,
  validRoi,
} from '../utils/roiMath'
import { STATUS_META } from '../constants/statusMeta'
import { FluorescenceCanvas, type ScreenRect } from './FluorescenceCanvas'

interface SelectWorkspaceProps {
  fields: BackendField[]
  groups: string[]
  method: BackendMethod
  batchStatuses: Map<string, string>
  deletedBatches: BackendDeletedBatch[]
  activeFieldId: string
  openFieldIds: string[]
  onSelectField: (id: string) => void
  onCloseFieldTab: (id: string) => void
  selectedRoiId: string | null
  onSelectRoi: (id: string | null) => void
  onCreateRoi: (fieldId: string, roi: [number, number, number, number, number, number]) => void
  onCommitRoi: (fieldId: string, roiId: string, roi: [number, number, number, number, number, number]) => void
  onToggleConfirmRoi: (fieldId: string, roiId: string, confirmed: boolean) => void
  onUpdateRoiNote: (fieldId: string, roiId: string, note: string) => void
  onDeleteRoi: (fieldId: string, roiId: string) => void
  onUndoRoi: () => void
  canUndoRoi: boolean
  onSetFieldStatus: (fieldId: string, status: BackendField['status']) => void
  onUpdateFieldNote: (fieldId: string, note: string) => void
  onSaveSampleManual: (fieldId: string, sample: BackendSample, primary: boolean) => Promise<void>
  onRequestDeleteScope: (scope: 'field' | 'section' | 'mouse', id: string) => void
  onRestoreLastDeleted: () => void
  globalZ: [number, number]
  onGlobalZChange: (z: [number, number]) => void
  onApplyGlobalZAll: () => void
  orgMode: OrgMode
  onOrgModeChange: (m: OrgMode) => void
  onOpenDirectories: () => void
  onPreparePreview: (fieldId: string) => void
  onSampleSaveError: (error: unknown) => void
  shortcutsBlocked?: boolean
  preparingPreview: boolean
  previewVersion: number
  canUndoReset: boolean
  onUndoReset: () => void
  onToast: (msg: string) => void
}

const glassPanel: React.CSSProperties = {
  background: 'rgba(18, 21, 28, 0.88)',
  backdropFilter: 'blur(14px)',
  border: '1px solid rgba(255, 255, 255, 0.11)',
  boxShadow: '0 14px 36px rgba(0, 0, 0, 0.48)',
  color: '#e2e8f0',
}

export const SelectWorkspace: React.FC<SelectWorkspaceProps> = ({
  fields,
  groups,
  method,
  batchStatuses,
  deletedBatches,
  activeFieldId,
  openFieldIds,
  onSelectField,
  onCloseFieldTab,
  selectedRoiId,
  onSelectRoi,
  onCreateRoi,
  onCommitRoi,
  onToggleConfirmRoi,
  onUpdateRoiNote,
  onDeleteRoi,
  onUndoRoi,
  canUndoRoi,
  onSetFieldStatus,
  onUpdateFieldNote,
  onSaveSampleManual,
  onRequestDeleteScope,
  onRestoreLastDeleted,
  globalZ,
  onGlobalZChange,
  onApplyGlobalZAll,
  orgMode,
  onOrgModeChange,
  onOpenDirectories,
  onPreparePreview,
  onSampleSaveError,
  shortcutsBlocked = false,
  preparingPreview,
  previewVersion,
  canUndoReset,
  onUndoReset,
  onToast,
}) => {
  const [zenMode, setZenMode] = useState(false)
  const [leftOpen, setLeftOpen] = useState(true)
  const [rightOpen, setRightOpen] = useState(true)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [collapsedNodes, setCollapsedNodes] = useState<Record<string, boolean>>({})
  const [roiScreenRect, setRoiScreenRect] = useState<ScreenRect | null>(null)
  const [inlineNoteOpen, setInlineNoteOpen] = useState(false)

  // Canvas view state
  const [tool, setTool] = useState<CanvasTool>('draw')
  const [displayMode, setDisplayMode] = useState<DisplayMode>('overlay')
  const [isMip, setIsMip] = useState(true)
  const [zSlice, setZSlice] = useState(1)
  const [gainTarget, setGainTarget] = useState(1.0)
  const [gainCell, setGainCell] = useState(1.0)
  const [brightness, setBrightness] = useState(1.0)
  const [zoomPct, setZoomPct] = useState(100)
  const [zoomAction, setZoomAction] = useState<{ seq: number; factor?: number; fit?: boolean }>({ seq: 0 })

  const activeField = useMemo(
    () => fields.find((f) => f.id === activeFieldId) || fields[0] || null,
    [fields, activeFieldId]
  )

  const activeRoi: BackendRoi | null = useMemo(
    () => activeField?.rois.find((r) => r.id === selectedRoiId) || null,
    [activeField, selectedRoiId]
  )

  // Sample editor local draft for active field
  const [sampleDraft, setSampleDraft] = useState<BackendSample>({
    group: '',
    mouse_id: '',
    section_id: '',
    field_id: '',
  })
  const [savingSample, setSavingSample] = useState(false)

  // Reset MIP/Z slice ONLY when switching to a different field (never when saving sample metadata)
  useEffect(() => {
    setIsMip(true)
    setZSlice(1)
  }, [activeField?.id])

  useEffect(() => {
    if (activeField) {
      setSampleDraft({ ...activeField.sample })
    }
  }, [activeField?.id, activeField?.sample?.group, activeField?.sample?.mouse_id, activeField?.sample?.section_id, activeField?.sample?.field_id])

  // Workspace keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (shortcutsBlocked || e.defaultPrevented || e.isComposing) return
      const target = document.activeElement
      if (target instanceof HTMLElement && (target.isContentEditable ||
        ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON', 'A'].includes(target.tagName))) return
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        if (canUndoRoi) onUndoRoi()
        return
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return
      if (e.key.toLowerCase() === 'b') {
        setTool('draw')
      } else if (e.key.toLowerCase() === 'v') {
        setTool('select')
      } else if (e.key.toLowerCase() === 'h') {
        setTool('pan')
      } else if (e.key.toLowerCase() === 'm') {
        setIsMip((v) => !v)
      } else if (e.key === '[' && activeField) {
        setIsMip(false)
        setZSlice((z) => Math.max(1, z - 1))
      } else if (e.key === ']' && activeField) {
        setIsMip(false)
        setZSlice((z) => Math.min(activeField.size_xyz[2], z + 1))
      } else if (e.key.toLowerCase() === 'f') {
        setZoomAction((a) => ({ seq: a.seq + 1, fit: true }))
      } else if (e.key === 'Delete' && activeRoi && activeField) {
        onDeleteRoi(activeField.id, activeRoi.id)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [activeField, activeRoi, canUndoRoi, onDeleteRoi, onUndoRoi, shortcutsBlocked])

  useEffect(() => {
    setInlineNoteOpen(false)
  }, [selectedRoiId, activeFieldId])

  const filteredFields = useMemo(() => {
    const q = search.trim().toLowerCase()
    return fields.filter((f) => {
      if (q) {
        const hay = `${f.name} ${f.sample.group} ${f.sample.mouse_id} ${f.sample.section_id} ${f.sample.field_id}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      if (statusFilter === 'all') return true
      if (statusFilter === 'missing') return Boolean(f.sample_review?.needs_review)
      if (statusFilter === 'alternative') return Boolean(f.sample_review?.source_alternative)
      if (statusFilter === 'pending') return f.rois.some((r) => r.decision === 'pending')
      const eff = fieldEffectiveStatus(f, batchStatuses)
      return eff === statusFilter
    })
  }, [fields, search, statusFilter, batchStatuses])

  const flatSortedFields = useMemo(
    () => [...filteredFields].sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true })),
    [filteredFields]
  )

  const stepField = (delta: number) => {
    const list = flatSortedFields.length ? flatSortedFields : fields
    if (!list.length) return
    const idx = list.findIndex((f) => f.id === activeField?.id)
    const next = list[(idx < 0 ? 0 : idx + delta + list.length) % list.length]
    if (next && next.id !== activeField?.id) onSelectField(next.id)
  }

  const goNextTodo = () => {
    const list = fields
    if (!list.length) return
    const start = Math.max(0, list.findIndex((f) => f.id === activeField?.id))
    for (let k = 1; k <= list.length; k++) {
      const f = list[(start + k) % list.length]
      if (
        (f.status === 'unreviewed' || f.rois.some((r) => r.decision === 'pending')) &&
        !f.sample_review?.needs_review &&
        !f.sample_review?.source_alternative
      ) {
        onSelectField(f.id)
        onToast(`已跳转至待处理视野：${f.name}`)
        return
      }
    }
    onToast('没有其他待框选的视野')
  }

  const openTabFields = useMemo(
    () => openFieldIds.map((id) => fields.find((f) => f.id === id)).filter(Boolean) as BackendField[],
    [openFieldIds, fields]
  )

  const pillPos = useMemo(() => {
    if (!roiScreenRect || !activeRoi) return null
    const cx = roiScreenRect.left + roiScreenRect.width / 2
    const clampedX = Math.max(165, Math.min(roiScreenRect.containerWidth - 165, cx))
    const top = Math.max(58, roiScreenRect.top - 44)
    return { left: clampedX, top }
  }, [roiScreenRect, activeRoi])

  const activeWarnings = useMemo(
    () => (activeRoi && activeField ? roiWarnings(activeRoi, activeField) : []),
    [activeRoi, activeField]
  )

  const toggleNode = (key: string) =>
    setCollapsedNodes((prev) => ({ ...prev, [key]: !prev[key] }))

  const updateCoord = (idx: number, raw: string) => {
    if (!activeField || !activeRoi) return
    const val = Math.round(Number(raw))
    if (!Number.isFinite(val)) return
    const next = [...activeRoi.roi] as [number, number, number, number, number, number]
    next[idx] = val
    if (!validRoi(next, activeField.size_xyz)) {
      onToast('坐标需为有效范围内的整数，且起点不能大于终点')
      return
    }
    onCommitRoi(activeField.id, activeRoi.id, next)
  }

  const lastDeleted = deletedBatches[deletedBatches.length - 1]
  const targetProtein = method.roles.target.protein || 'MOAB2'
  const cellProtein = method.roles.cell.protein || 'IBA1'

  const renderFieldLeaf = (f: BackendField) => {
    const active = f.id === activeField?.id
    const eff = fieldEffectiveStatus(f, batchStatuses)
    const meta = STATUS_META[eff]
    return (
      <div key={f.id} className="group flex items-center gap-1">
        <button
          onClick={() => onSelectField(f.id)}
          className="flex-1 min-w-0 flex items-center justify-between gap-1.5 px-2 py-1.5 rounded-lg text-left transition-all"
          style={{
            background: active ? 'rgba(56, 189, 248, 0.16)' : 'transparent',
            border: active ? '1px solid rgba(56, 189, 248, 0.45)' : '1px solid transparent',
          }}
        >
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <span
                className="inline-flex items-center justify-center w-3 text-[11px] leading-none font-bold shrink-0"
                style={{ color: meta.dot }}
                title={meta.label}
                aria-label={meta.label}
              >
                {meta.glyph}
              </span>
              <span className="text-[11.5px] font-medium truncate text-slate-100" title={f.path}>
                {f.name}
              </span>
            </div>
            <div className="text-[10px] pl-4 font-mono-num text-slate-400 truncate flex items-center gap-1.5">
              <span>{f.sample.mouse_id || '待核对'}</span>
              <span>·</span>
              <span>
                {keptCount(f)}/{f.rois.length} ROI
              </span>
              {!f.preview_ready && <span className="text-slate-500">· 未预览</span>}
            </div>
          </div>
        </button>
        <button
          onClick={(e) => {
            e.stopPropagation()
            onRequestDeleteScope('field', f.id)
          }}
          title={`从项目移除视野 ${f.name}（不删磁盘原图）`}
          aria-label={`从项目移除视野 ${f.name}`}
          className="opacity-0 group-hover:opacity-100 focus-visible:opacity-100 p-1 rounded hover:bg-rose-500/20 text-slate-500 hover:text-rose-400 transition-opacity shrink-0"
        >
          <Trash2 className="w-3 h-3" />
        </button>
      </div>
    )
  }

  if (!activeField) {
    return (
      <div className="flex-1 flex flex-col items-center justify-center bg-[#06080d] text-slate-200 p-6 text-center">
        <div className="max-w-md w-full p-7 rounded-2xl space-y-4" style={glassPanel}>
          <div className="w-12 h-12 rounded-2xl bg-indigo-500/20 border border-indigo-400/30 flex items-center justify-center mx-auto text-indigo-300">
            <FolderPlus className="w-6 h-6" />
          </div>
          <div className="space-y-1.5">
            <h3 className="text-[16px] font-semibold text-white">当前视野列表为空</h3>
            <p className="text-[12.5px] text-slate-400 leading-relaxed">
              支持单时间点三维 OIB / ND2 / IMS 原图（全程只读）。点击下方按钮通过系统弹窗选择文件夹或直接选图像文件载入。
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2.5 pt-1">
            <button
              onClick={onOpenDirectories}
              className="flex items-center gap-1.5 px-4 h-9 rounded-lg text-[12.5px] font-medium bg-indigo-500 hover:bg-indigo-400 text-white"
            >
              <FolderPlus className="w-4 h-4" />
              添加数据目录 / 文件
            </button>
            {lastDeleted && (
              <button
                onClick={onRestoreLastDeleted}
                className="flex items-center gap-1.5 px-3.5 h-9 rounded-lg text-[12.5px] font-medium bg-white/10 hover:bg-white/15 border border-white/15 text-slate-200"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                恢复删除 ({lastDeleted.fields.length})
              </button>
            )}
            {canUndoReset && (
              <button
                onClick={onUndoReset}
                className="flex items-center gap-1.5 px-3.5 h-9 rounded-lg text-[12.5px] font-medium bg-white/10 hover:bg-white/15 border border-white/15 text-slate-200"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                恢复上次清空前记录
              </button>
            )}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="relative flex-1 flex flex-col min-h-0 overflow-hidden bg-[#06080d]">
      {/* ================= Full-Bleed Real Optical Fluorescence Canvas ================= */}
      <FluorescenceCanvas
        field={activeField}
        method={method}
        globalZ={globalZ}
        tool={tool}
        displayMode={displayMode}
        isMip={isMip}
        zSlice={zSlice}
        gainTarget={gainTarget}
        gainCell={gainCell}
        brightness={brightness}
        selectedRoiId={selectedRoiId}
        onSelectRoi={onSelectRoi}
        onCreateRoi={(roi) => onCreateRoi(activeField.id, roi)}
        onCommitRoi={(roiId, roi) => onCommitRoi(activeField.id, roiId, roi)}
        onSelectedRoiRect={setRoiScreenRect}
        onZoomReadout={(scale) => setZoomPct(Math.round(scale * 100))}
        onPreparePreview={() => onPreparePreview(activeField.id)}
        preparingPreview={preparingPreview}
        previewVersion={previewVersion}
        zoomAction={zoomAction}
      />

      {/* ================= Top Floating Multi-FOV Tabs + Field Nav + Zen ================= */}
      <div className="pointer-events-none absolute top-3 left-3 right-3 z-20 flex items-center justify-between gap-2">
        <div className="pointer-events-auto flex items-center gap-1.5 min-w-0">
          {!zenMode && (
            <button
              onClick={() => setLeftOpen((v) => !v)}
              title="切换左侧视野浮卡"
              aria-label="切换左侧视野浮卡"
              className="h-8 w-8 rounded-lg flex items-center justify-center transition-colors hover:bg-white/10"
              style={glassPanel}
            >
              <PanelLeft className="w-4 h-4 text-slate-300" />
            </button>
          )}
          <div className="flex items-center gap-1 p-1 rounded-xl max-w-[50vw] overflow-x-auto" style={glassPanel}>
            {openTabFields.map((f) => {
              const isAct = f.id === activeField.id
              const meta = STATUS_META[fieldEffectiveStatus(f, batchStatuses)]
              return (
                <div
                  key={f.id}
                  role="button"
                  tabIndex={0}
                  onClick={() => onSelectField(f.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault()
                      onSelectField(f.id)
                    }
                  }}
                  className="flex items-center gap-1.5 px-2.5 h-6 rounded-lg text-[11.5px] font-mono-num cursor-pointer shrink-0 transition-all"
                  style={{
                    background: isAct ? 'rgba(99, 102, 241, 0.28)' : 'transparent',
                    color: isAct ? '#f8fafc' : '#94a3b8',
                    border: isAct ? '1px solid rgba(129, 140, 248, 0.45)' : '1px solid transparent',
                  }}
                >
                  <span
                    className="inline-flex items-center justify-center w-3 text-[11px] leading-none font-bold shrink-0"
                    style={{ color: meta.dot }}
                    title={meta.label}
                    aria-label={meta.label}
                  >
                    {meta.glyph}
                  </span>
                  <span className="truncate max-w-[150px]">{f.name}</span>
                  {openTabFields.length > 1 && (
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        onCloseFieldTab(f.id)
                      }}
                      title={`关闭视野标签 ${f.name}`}
                      aria-label={`关闭视野标签 ${f.name}`}
                      className="p-0.5 rounded hover:bg-white/15 text-slate-400 hover:text-white"
                    >
                      <X className="w-2.5 h-2.5" />
                    </button>
                  )}
                </div>
              )
            })}
          </div>
          <span
            className="hidden xl:inline-flex items-center px-2.5 h-8 rounded-lg text-[11px] font-mono-num text-slate-300 shrink-0"
            style={glassPanel}
          >
            {activeField.size_xyz.join('×')} px · {activeField.channels.length}Ch ·{' '}
            {isMip ? 'MIP' : `Z ${zSlice}/${activeField.size_xyz[2]}`}
          </span>
        </div>

        <div className="pointer-events-auto flex items-center gap-1.5 shrink-0">
          <div className="flex items-center rounded-lg overflow-hidden" style={glassPanel}>
            <button
              onClick={() => stepField(-1)}
              title="上一视野"
              aria-label="上一视野"
              className="h-8 w-7 flex items-center justify-center hover:bg-white/10 text-slate-300"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
            </button>
            <button
              onClick={() => stepField(1)}
              title="下一视野"
              aria-label="下一视野"
              className="h-8 w-7 flex items-center justify-center hover:bg-white/10 text-slate-300 border-l border-white/10"
            >
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
          <button
            onClick={goNextTodo}
            aria-label="跳转到下一待框选视野"
            className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg text-[11.5px] font-medium hover:bg-white/10"
            style={glassPanel}
          >
            <SkipForward className="w-3.5 h-3.5 text-emerald-400" />
            <span className="hidden sm:inline">下一待框选</span>
          </button>
          {canUndoRoi && (
            <button
              onClick={onUndoRoi}
              title="撤销上次选区修改 (Ctrl+Z)"
              aria-label="撤销上次选区修改"
              className="flex items-center gap-1 px-2 h-8 rounded-lg text-[11.5px] hover:bg-white/10"
              style={glassPanel}
            >
              <Undo2 className="w-3.5 h-3.5 text-amber-300" />
              <span className="hidden lg:inline">撤销</span>
            </button>
          )}
          <button
            onClick={() => setZenMode((z) => !z)}
            title="禅模式：隐藏或显示四周浮卡"
            aria-label={zenMode ? '退出禅模式' : '进入禅模式'}
            className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg text-[11.5px] font-medium hover:bg-white/10"
            style={{
              ...glassPanel,
              borderColor: zenMode ? 'rgba(56, 189, 248, 0.6)' : 'rgba(255, 255, 255, 0.11)',
              color: zenMode ? '#38bdf8' : '#e2e8f0',
            }}
          >
            {zenMode ? <Eye className="w-3.5 h-3.5" /> : <EyeOff className="w-3.5 h-3.5" />}
            <span className="hidden md:inline">{zenMode ? '退出禅模式' : '禅模式'}</span>
          </button>
          {!zenMode && (
            <button
              onClick={() => setRightOpen((v) => !v)}
              title="切换右侧 ROI 检查浮卡"
              aria-label="切换右侧 ROI 检查浮卡"
              className="h-8 w-8 rounded-lg flex items-center justify-center hover:bg-white/10"
              style={glassPanel}
            >
              <PanelRight className="w-4 h-4 text-slate-300" />
            </button>
          )}
        </div>
      </div>

      {/* ================= Penpot Inline Contextual ROI Action Pill ================= */}
      {activeRoi && pillPos && (
        <div
          className="absolute z-30 -translate-x-1/2 flex flex-col items-center gap-1.5"
          style={{ left: pillPos.left, top: pillPos.top }}
        >
          <div
            className="flex items-center gap-1 px-1.5 py-1 rounded-xl text-[11.5px] whitespace-nowrap"
            style={{
              background: 'rgba(15, 19, 28, 0.94)',
              backdropFilter: 'blur(14px)',
              border: '1px solid rgba(250, 204, 21, 0.45)',
              boxShadow: '0 10px 28px rgba(0, 0, 0, 0.6)',
              color: '#f8fafc',
            }}
          >
            <span className="px-1.5 font-mono-num font-bold text-amber-300">{activeRoi.id}</span>
            <span className="w-px h-3.5 bg-white/15" />
            <button
              onClick={() => {
                const next = activeRoi.decision !== 'keep'
                onToggleConfirmRoi(activeField.id, activeRoi.id, next)
                onToast(next ? `已确认纳入 ${activeRoi.id}` : `${activeRoi.id} 已设为待确认`)
              }}
              className="flex items-center gap-1 px-2 py-0.5 rounded-lg font-medium transition-colors"
              style={{
                background: activeRoi.decision === 'keep' ? 'rgba(16, 185, 129, 0.22)' : 'rgba(56, 189, 248, 0.25)',
                color: activeRoi.decision === 'keep' ? '#34d399' : '#38bdf8',
              }}
            >
              <Check className="w-3 h-3" />
              {activeRoi.decision === 'keep' ? '已纳入' : '确认纳入'}
            </button>
            <span className="px-1.5 text-[11px] font-mono-num text-slate-300">
              Z {activeRoi.roi[4]}–{activeRoi.roi[5]}
            </span>
            <button
              onClick={() => setInlineNoteOpen((v) => !v)}
              className="flex items-center gap-1 px-2 py-0.5 rounded-lg hover:bg-white/10 text-slate-300"
            >
              <MessageSquare className="w-3 h-3" />
              备注
            </button>
            <button
              onClick={() => onDeleteRoi(activeField.id, activeRoi.id)}
              className="flex items-center gap-1 px-2 py-0.5 rounded-lg hover:bg-red-500/20 text-red-400"
            >
              <Trash2 className="w-3 h-3" />
              删除
            </button>
          </div>
          {inlineNoteOpen && (
            <div
              className="p-2 rounded-xl w-64"
              style={{
                background: 'rgba(15, 19, 28, 0.96)',
                border: '1px solid rgba(255,255,255,0.16)',
                boxShadow: '0 12px 30px rgba(0,0,0,0.65)',
              }}
            >
              <input
                autoFocus
                value={activeRoi.note || ''}
                onChange={(e) => onUpdateRoiNote(activeField.id, activeRoi.id, e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === 'Escape') setInlineNoteOpen(false)
                }}
                placeholder="输入 ROI 复核备注，回车完成…"
                className="w-full h-7 px-2 rounded-lg bg-white/10 text-[11.5px] text-white outline-none border border-white/10"
              />
            </div>
          )}
        </div>
      )}

      {/* ================= Left Floating Frosted-Glass Field-List Card ================= */}
      {!zenMode && leftOpen && (
        <aside
          className="absolute top-14 left-3 bottom-16 w-[252px] z-20 rounded-2xl flex flex-col overflow-hidden"
          style={glassPanel}
        >
          <div className="px-3 py-2.5 flex items-center justify-between border-b border-white/10">
            <div className="flex items-center gap-2">
              <span className="text-[12px] font-semibold text-slate-100">视野队列</span>
              <span className="px-1.5 py-0.2 rounded-full text-[10.5px] font-mono-num bg-white/10 text-slate-300">
                {filteredFields.length}/{fields.length}
              </span>
            </div>
            <button
              onClick={onOpenDirectories}
              className="flex items-center gap-1 px-2 py-1 rounded-lg text-[11px] font-medium bg-indigo-500/90 hover:bg-indigo-500 text-white"
            >
              <FolderPlus className="w-3 h-3" />
              目录/文件
            </button>
          </div>

          <div className="p-2 space-y-1.5 border-b border-white/10">
            <div className="flex items-center gap-1.5 px-2 h-7 rounded-lg bg-white/5 border border-white/10">
              <Search className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索文件名 / 组别 / 鼠号"
                className="flex-1 bg-transparent outline-none text-[11.5px] text-slate-100 placeholder:text-slate-500"
              />
            </div>
            <div className="grid grid-cols-2 gap-1.5">
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                className="h-6 px-1.5 rounded-md bg-white/5 border border-white/10 text-[11px] text-slate-200 outline-none"
              >
                <option value="all" className="bg-slate-900">全部状态</option>
                <option value="unreviewed" className="bg-slate-900">待框选</option>
                <option value="pending" className="bg-slate-900">有待确认框</option>
                <option value="selected" className="bg-slate-900">已选区</option>
                <option value="complete" className="bg-slate-900">已完成</option>
                <option value="missing" className="bg-slate-900">样本待核对</option>
                <option value="alternative" className="bg-slate-900">重复来源</option>
                <option value="empty" className="bg-slate-900">无合格目标</option>
                <option value="excluded" className="bg-slate-900">已排除</option>
              </select>
              <select
                value={orgMode}
                onChange={(e) => onOrgModeChange(e.target.value as OrgMode)}
                className="h-6 px-1.5 rounded-md bg-white/5 border border-white/10 text-[11px] text-slate-200 outline-none"
              >
                <option value="hierarchy" className="bg-slate-900">按组层级</option>
                <option value="filename_order" className="bg-slate-900">文件名顺序</option>
              </select>
            </div>
            {lastDeleted && (
              <button
                onClick={onRestoreLastDeleted}
                className="w-full h-6 px-2 rounded-md bg-amber-500/15 hover:bg-amber-500/25 border border-amber-500/30 text-[10.5px] text-amber-300 flex items-center justify-center gap-1"
              >
                <RotateCcw className="w-3 h-3" />
                恢复上次删除 · {lastDeleted.fields.length} 视野
              </button>
            )}
          </div>

          <div className="flex-1 overflow-y-auto p-1.5 space-y-1">
            {orgMode === 'filename_order' ? (
              flatSortedFields.map(renderFieldLeaf)
            ) : (
              <>
                {filteredFields.some((f) => f.sample_review?.needs_review) && (
                  <div>
                    <button
                      onClick={() => toggleNode('__review__')}
                      className="w-full flex items-center justify-between px-2 py-1 rounded-md text-[10.5px] font-semibold text-rose-400 hover:bg-white/5"
                    >
                      <span className="flex items-center gap-1">
                        {collapsedNodes['__review__'] ? (
                          <ChevronRightSm className="w-3 h-3" />
                        ) : (
                          <ChevronDown className="w-3 h-3" />
                        )}
                        待核对 · 暂不统计
                      </span>
                      <span className="font-mono-num">
                        {filteredFields.filter((f) => f.sample_review?.needs_review).length}
                      </span>
                    </button>
                    {!collapsedNodes['__review__'] && (
                      <div className="mt-0.5 space-y-0.5">
                        {filteredFields.filter((f) => f.sample_review?.needs_review).map(renderFieldLeaf)}
                      </div>
                    )}
                  </div>
                )}

                {groupsOf(
                  filteredFields.filter((f) => !f.sample_review?.needs_review),
                  (f) => f.sample.group,
                  groups
                ).map(([groupName, groupList]) => {
                  const gKey = `g:${groupName}`
                  const gCollapsed = !!collapsedNodes[gKey]
                  return (
                    <div key={gKey}>
                      <button
                        onClick={() => toggleNode(gKey)}
                        className="w-full flex items-center justify-between px-2 py-1 rounded-md text-[10.5px] font-semibold uppercase tracking-wide text-slate-300 hover:bg-white/5"
                      >
                        <span className="flex items-center gap-1 truncate">
                          {gCollapsed ? <ChevronRightSm className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                          {groupName}
                        </span>
                        <span className="font-mono-num text-slate-400">{groupList.length}</span>
                      </button>
                      {!gCollapsed && (
                        <div className="pl-2 mt-0.5 space-y-0.5">
                          {groupsOf(groupList, (f) => f.sample.mouse_id).map(([mouseName, mouseList]) => {
                            const mKey = `${gKey}/m:${mouseName}`
                            const mCollapsed = !!collapsedNodes[mKey]
                            return (
                              <div key={mKey}>
                                <div className="group flex items-center gap-1">
                                  <button
                                    onClick={() => toggleNode(mKey)}
                                    className="flex-1 flex items-center justify-between px-1.5 py-0.5 rounded text-[10.5px] text-slate-400 hover:bg-white/5"
                                  >
                                    <span className="flex items-center gap-1 truncate">
                                      {mCollapsed ? (
                                        <ChevronRightSm className="w-2.5 h-2.5" />
                                      ) : (
                                        <ChevronDown className="w-2.5 h-2.5" />
                                      )}
                                      {mouseName}
                                    </span>
                                    <span className="font-mono-num">{mouseList.length}</span>
                                  </button>
                                  <button
                                    onClick={() => onRequestDeleteScope('mouse', mouseList[0].id)}
                                    title={`移除小鼠 ${mouseName} 全部视野`}
                                    aria-label={`移除小鼠 ${mouseName} 全部视野`}
                                    className="opacity-0 group-hover:opacity-100 focus-visible:opacity-100 p-0.5 rounded text-slate-500 hover:text-rose-400"
                                  >
                                    <Trash2 className="w-2.5 h-2.5" />
                                  </button>
                                </div>
                                {!mCollapsed && (
                                  <div className="pl-1.5 mt-0.5 space-y-0.5">
                                    {mouseList.map(renderFieldLeaf)}
                                  </div>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  )
                })}
              </>
            )}
            {filteredFields.length === 0 && (
              <div className="py-8 text-center text-[11.5px] text-slate-500">当前筛选下没有视野</div>
            )}
          </div>
        </aside>
      )}

      {/* ================= Right Floating Frosted-Glass ROI Inspector Card ================= */}
      {!zenMode && rightOpen && (
        <aside
          className="absolute top-14 right-3 bottom-16 w-[264px] z-20 rounded-2xl flex flex-col overflow-y-auto p-3 space-y-3"
          style={glassPanel}
        >
          {/* Global Z */}
          <div className="p-2.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[11.5px] font-semibold text-slate-200">全局 Z 范围</span>
              <button
                onClick={onApplyGlobalZAll}
                className="text-[10.5px] px-2 py-0.5 rounded bg-indigo-500/25 text-indigo-300 hover:bg-indigo-500/40"
              >
                应用全部
              </button>
            </div>
            <div className="grid grid-cols-[minmax(0,1fr)_12px_minmax(0,1fr)] items-center gap-1">
              <input
                type="number"
                min={1}
                max={activeField.size_xyz[2]}
                value={globalZ[0]}
                onChange={(e) => onGlobalZChange([Math.max(1, Number(e.target.value) || 1), globalZ[1]])}
                className="w-full min-w-0 h-7 px-2 rounded-md bg-black/35 border border-white/10 text-[11.5px] font-mono-num text-white outline-none"
              />
              <span className="text-center text-slate-500">–</span>
              <input
                type="number"
                min={1}
                max={activeField.size_xyz[2]}
                value={globalZ[1]}
                onChange={(e) => onGlobalZChange([globalZ[0], Math.max(1, Number(e.target.value) || 1)])}
                className="w-full min-w-0 h-7 px-2 rounded-md bg-black/35 border border-white/10 text-[11.5px] font-mono-num text-white outline-none"
              />
            </div>
          </div>

          {/* ROI Stats & Exact 1-based Coordinates */}
          <div className="p-2.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[11.5px] font-semibold text-slate-200">
                ROI 选区 ({keptCount(activeField)}/{activeField.rois.length})
              </span>
              <span className="text-[10px] text-slate-400">按 B 拖动画框</span>
            </div>
            <div className="space-y-1 max-h-32 overflow-y-auto">
              {activeField.rois.map((r) => {
                const sel = r.id === selectedRoiId
                const bx = roiRect(r.roi)
                return (
                  <button
                    key={r.id}
                    onClick={() => {
                      onSelectRoi(r.id)
                      setTool('select')
                    }}
                    className="w-full flex items-center justify-between px-2 py-1.5 rounded-lg text-left transition-colors"
                    style={{
                      background: sel ? 'rgba(250, 204, 21, 0.14)' : 'rgba(255,255,255,0.03)',
                      border: sel ? '1px solid rgba(250, 204, 21, 0.5)' : '1px solid transparent',
                    }}
                  >
                    <span className="flex items-center gap-1.5 text-[11.5px] font-mono-num">
                      <span
                        className="inline-flex items-center justify-center w-3 text-[11px] leading-none font-bold"
                        style={{ color: r.decision === 'keep' ? '#34d399' : '#60a5fa' }}
                        title={r.decision === 'keep' ? '已确认纳入' : '待确认'}
                        aria-label={r.decision === 'keep' ? '已确认纳入' : '待确认'}
                      >
                        {r.decision === 'keep' ? '✓' : '◔'}
                      </span>
                      {r.id}
                    </span>
                    <span className="text-[10.5px] font-mono-num text-slate-400">
                      {bx.w}×{bx.h}px
                    </span>
                  </button>
                )
              })}
              {activeField.rois.length === 0 && (
                <div className="py-3 text-center text-[11px] text-slate-500">
                  暂无选区，按 B 拖动即可自动纳入
                </div>
              )}
            </div>

            {activeRoi && (
              <div className="pt-2 border-t border-white/10 space-y-2">
                <div className="grid grid-cols-[16px_minmax(0,1fr)_8px_minmax(0,1fr)] items-center gap-1 text-[11px]">
                  <span className="font-mono-num text-slate-400">X</span>
                  <input
                    type="number"
                    min={1}
                    max={activeField.size_xyz[0]}
                    value={activeRoi.roi[0]}
                    onChange={(e) => updateCoord(0, e.target.value)}
                    className="w-full min-w-0 h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                  />
                  <span className="text-center text-slate-500">–</span>
                  <input
                    type="number"
                    min={1}
                    max={activeField.size_xyz[0]}
                    value={activeRoi.roi[1]}
                    onChange={(e) => updateCoord(1, e.target.value)}
                    className="w-full min-w-0 h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                  />
                  <span className="font-mono-num text-slate-400">Y</span>
                  <input
                    type="number"
                    min={1}
                    max={activeField.size_xyz[1]}
                    value={activeRoi.roi[2]}
                    onChange={(e) => updateCoord(2, e.target.value)}
                    className="w-full min-w-0 h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                  />
                  <span className="text-center text-slate-500">–</span>
                  <input
                    type="number"
                    min={1}
                    max={activeField.size_xyz[1]}
                    value={activeRoi.roi[3]}
                    onChange={(e) => updateCoord(3, e.target.value)}
                    className="w-full min-w-0 h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                  />
                </div>
                <div className="text-[10.5px] font-mono-num text-slate-400">
                  物理尺寸：
                  {((activeRoi.roi[1] - activeRoi.roi[0] + 1) * activeField.spacing_xyz_um[0]).toFixed(1)} ×{' '}
                  {((activeRoi.roi[3] - activeRoi.roi[2] + 1) * activeField.spacing_xyz_um[1]).toFixed(1)} ×{' '}
                  {((activeRoi.roi[5] - activeRoi.roi[4] + 1) * activeField.spacing_xyz_um[2]).toFixed(1)} µm
                </div>
                {activeWarnings.length > 0 && (
                  <div className="p-2 rounded-lg bg-amber-500/15 border border-amber-500/30 text-[10.5px] text-amber-300 space-y-1">
                    {activeWarnings.map((w, i) => (
                      <div key={i} className="flex items-start gap-1">
                        <AlertTriangle className="w-3 h-3 shrink-0 mt-0.5" />
                        <span>{w}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Sample Info & Validation */}
          <div className="p-2.5 rounded-xl bg-white/5 border border-white/10 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-[11.5px] font-semibold text-slate-200">样本属性与校验</span>
              <span
                className="text-[10px] px-1.5 py-0.5 rounded-full"
                style={{
                  background: activeField.sample_review?.needs_review
                    ? 'rgba(239,68,68,0.2)'
                    : 'rgba(16,185,129,0.2)',
                  color: activeField.sample_review?.needs_review ? '#fca5a5' : '#6ee7b7',
                }}
              >
                {activeField.sample_review?.needs_review
                  ? '待核对'
                  : activeField.sample_review?.source_alternative
                  ? '重复来源'
                  : '已通过'}
              </span>
            </div>
            {activeField.sample_review?.reasons && activeField.sample_review.reasons.length > 0 && (
              <div className="text-[10.5px] text-rose-300 leading-snug">
                {activeField.sample_review.reasons.join('；')}
              </div>
            )}
            <div className="grid grid-cols-2 gap-1.5 text-[11px]">
              <label className="space-y-0.5">
                <span className="text-slate-400">组别</span>
                <input
                  list="select-groups-datalist"
                  value={sampleDraft.group}
                  onChange={(e) => setSampleDraft((s) => ({ ...s, group: e.target.value }))}
                  className="w-full h-6 px-1.5 rounded bg-black/35 border border-white/10 text-white outline-none"
                />
                <datalist id="select-groups-datalist">
                  {groups.map((g) => (
                    <option key={g} value={g} />
                  ))}
                </datalist>
              </label>
              <label className="space-y-0.5">
                <span className="text-slate-400">小鼠</span>
                <input
                  value={sampleDraft.mouse_id}
                  onChange={(e) => setSampleDraft((s) => ({ ...s, mouse_id: e.target.value }))}
                  className="w-full h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                />
              </label>
              <label className="space-y-0.5">
                <span className="text-slate-400">脑片</span>
                <input
                  value={sampleDraft.section_id}
                  onChange={(e) => setSampleDraft((s) => ({ ...s, section_id: e.target.value }))}
                  className="w-full h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                />
              </label>
              <label className="space-y-0.5">
                <span className="text-slate-400">视野</span>
                <input
                  value={sampleDraft.field_id}
                  onChange={(e) => setSampleDraft((s) => ({ ...s, field_id: e.target.value }))}
                  className="w-full h-6 px-1.5 rounded bg-black/35 border border-white/10 font-mono-num text-white outline-none"
                />
              </label>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                disabled={savingSample}
                onClick={async () => {
                  setSavingSample(true)
                  try {
                    await onSaveSampleManual(activeField.id, sampleDraft, false)
                  } catch (error) {
                    onSampleSaveError(error)
                  } finally {
                    setSavingSample(false)
                  }
                }}
                className="flex-1 h-6 rounded bg-indigo-500/80 hover:bg-indigo-500 text-white text-[10.5px] font-medium disabled:opacity-50"
              >
                保存并校验
              </button>
              {(activeField.sample_review?.duplicate_ids?.length || 0) > 1 &&
                activeField.sample_review?.primary_id !== activeField.id && (
                  <button
                    disabled={savingSample}
                    onClick={async () => {
                      setSavingSample(true)
                      try {
                        await onSaveSampleManual(activeField.id, sampleDraft, true)
                      } catch (error) {
                        onSampleSaveError(error)
                      } finally {
                        setSavingSample(false)
                      }
                    }}
                    className="flex items-center gap-1 px-2 h-6 rounded bg-emerald-500/25 hover:bg-emerald-500/40 text-emerald-300 text-[10.5px]"
                  >
                    <Star className="w-2.5 h-2.5" />
                    主来源
                  </button>
                )}
            </div>

            <input
              value={activeField.review_note || ''}
              onChange={(e) => onUpdateFieldNote(activeField.id, e.target.value)}
              placeholder="视野审阅备注…"
              className="w-full h-6 px-2 rounded bg-black/35 border border-white/10 text-[11px] text-white outline-none"
            />

            <div className="flex items-center gap-1 pt-0.5">
              <button
                onClick={() => onSetFieldStatus(activeField.id, 'empty')}
                className="flex-1 h-6 rounded bg-white/5 hover:bg-white/10 border border-white/10 text-[10.5px]"
              >
                无目标
              </button>
              <button
                onClick={() => onSetFieldStatus(activeField.id, 'excluded')}
                className="flex-1 h-6 rounded bg-white/5 hover:bg-white/10 border border-white/10 text-[10.5px]"
              >
                排除
              </button>
              <button
                onClick={() => onSetFieldStatus(activeField.id, 'unreviewed')}
                title="重置未审"
                aria-label="重置为未审阅"
                className="px-1.5 h-6 rounded bg-white/5 hover:bg-white/10 border border-white/10"
              >
                <RotateCcw className="w-3 h-3" />
              </button>
            </div>
          </div>
        </aside>
      )}

      {/* ================= Bottom Centered Penpot / tldraw Floating Capsule Dock ================= */}
      <div
        className="absolute bottom-3.5 left-1/2 -translate-x-1/2 z-20 max-w-[calc(100%-24px)] flex items-center gap-2 px-2.5 py-1.5 rounded-2xl whitespace-nowrap overflow-x-auto"
        style={{
          background: 'rgba(15, 19, 28, 0.9)',
          backdropFilter: 'blur(16px)',
          border: '1px solid rgba(255, 255, 255, 0.13)',
          boxShadow: '0 14px 36px rgba(0, 0, 0, 0.58)',
          color: '#e2e8f0',
        }}
      >
        {/* Tools */}
        <div className="flex items-center bg-white/5 rounded-xl p-0.5 shrink-0">
          {(
            [
              { id: 'draw', label: '画框', key: 'B', icon: <SquareDashedMousePointer className="w-3.5 h-3.5" /> },
              { id: 'select', label: '调整', key: 'V', icon: <MousePointer2 className="w-3.5 h-3.5" /> },
              { id: 'pan', label: '平移', key: 'H', icon: <Hand className="w-3.5 h-3.5" /> },
            ] as const
          ).map((t) => (
            <button
              key={t.id}
              onClick={() => setTool(t.id)}
              title={`${t.label} (${t.key})`}
              className="flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11.5px] font-medium transition-all"
              style={{
                background: tool === t.id ? '#0ea5e9' : 'transparent',
                color: tool === t.id ? '#04121d' : '#cbd5e1',
              }}
            >
              {t.icon}
              {t.label}
            </button>
          ))}
        </div>

        <span className="w-px h-5 bg-white/15 shrink-0" />

        {/* Dynamic Channel Mode */}
        <select
          value={displayMode}
          onChange={(e) => setDisplayMode(e.target.value as DisplayMode)}
          className="h-7 px-2 rounded-lg text-[11px] bg-white/8 text-slate-100 border border-white/10 outline-none shrink-0"
        >
          <option value="overlay" className="bg-slate-900">
            {targetProtein} + {cellProtein}
          </option>
          <option value="target" className="bg-slate-900">
            仅 {targetProtein}
          </option>
          <option value="cell" className="bg-slate-900">
            仅 {cellProtein}
          </option>
        </select>

        <span className="w-px h-5 bg-white/15 shrink-0" />

        {/* MIP + Z Scrubber */}
        <div className="flex items-center gap-1.5 shrink-0 text-[11px]">
          <button
            onClick={() => setIsMip((v) => !v)}
            className="flex items-center gap-1 px-2 h-6 rounded-md font-medium"
            style={{
              background: isMip ? 'rgba(56, 189, 248, 0.22)' : 'rgba(255,255,255,0.06)',
              color: isMip ? '#38bdf8' : '#94a3b8',
              border: `1px solid ${isMip ? 'rgba(56,189,248,0.45)' : 'rgba(255,255,255,0.08)'}`,
            }}
          >
            <Layers className="w-3 h-3" />
            MIP
          </button>
          <input
            type="range"
            min={1}
            max={Math.max(1, activeField.size_xyz[2])}
            value={zSlice}
            onChange={(e) => {
              setIsMip(false)
              setZSlice(Number(e.target.value))
            }}
            className="w-16 accent-sky-400"
          />
          <span className="font-mono-num text-[10.5px] text-slate-300 w-9">
            {isMip ? 'ALL' : `Z${zSlice}/${activeField.size_xyz[2]}`}
          </span>
        </div>

        <span className="hidden lg:block w-px h-5 bg-white/15 shrink-0" />

        {/* Gain & Brightness Sliders (dbl-click resets to 1.0x) */}
        <div className="hidden lg:flex items-center gap-2.5 text-[10.5px] shrink-0">
          <label className="flex items-center gap-1 text-emerald-300" title="双击重置 1.0×">
            <span>{targetProtein}</span>
            <input
              type="range"
              min={0.2}
              max={3.0}
              step={0.1}
              value={gainTarget}
              onChange={(e) => setGainTarget(Number(e.target.value))}
              onDoubleClick={() => setGainTarget(1.0)}
              className="w-12 accent-emerald-400"
            />
          </label>
          <label className="flex items-center gap-1 text-fuchsia-300" title="双击重置 1.0×">
            <span>{cellProtein}</span>
            <input
              type="range"
              min={0.2}
              max={3.0}
              step={0.1}
              value={gainCell}
              onChange={(e) => setGainCell(Number(e.target.value))}
              onDoubleClick={() => setGainCell(1.0)}
              className="w-12 accent-fuchsia-400"
            />
          </label>
          <label className="flex items-center gap-1 text-slate-300" title="整体亮度（双击重置 1.0×）">
            <span>亮</span>
            <input
              type="range"
              min={0.3}
              max={2.5}
              step={0.1}
              value={brightness}
              onChange={(e) => setBrightness(Number(e.target.value))}
              onDoubleClick={() => setBrightness(1.0)}
              className="w-10 accent-sky-400"
            />
          </label>
        </div>

        <span className="w-px h-5 bg-white/15 shrink-0" />

        {/* Zoom Controls */}
        <div className="flex items-center gap-0.5 shrink-0">
          <button
            onClick={() => setZoomAction((a) => ({ seq: a.seq + 1, factor: 0.8 }))}
            className="p-1 rounded hover:bg-white/10"
            title="缩小"
            aria-label="缩小画布"
          >
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <span className="text-[11px] font-mono-num w-10 text-center text-slate-300">{zoomPct}%</span>
          <button
            onClick={() => setZoomAction((a) => ({ seq: a.seq + 1, factor: 1.25 }))}
            className="p-1 rounded hover:bg-white/10"
            title="放大"
            aria-label="放大画布"
          >
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={() => setZoomAction((a) => ({ seq: a.seq + 1, fit: true }))}
            className="p-1 rounded hover:bg-white/10"
            title="适应窗口 (F)"
            aria-label="缩放以适应窗口"
          >
            <Maximize2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
    </div>
  )
}
