import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Play,
  Square,
  Crosshair,
  CheckCircle2,
  FileSpreadsheet,
  FolderOutput,
  BookOpen,
  Sliders,
  Activity,
  Download,
  ExternalLink,
  ShieldCheck,
  FolderSearch,
  PlugZap,
  RotateCcw,
  AlertTriangle,
  Loader2,
  MonitorSmartphone,
  Wrench,
  Table2,
  Columns3,
} from 'lucide-react'
import type {
  BackendAnalysisResultRow,
  BackendAnalysisStatus,
  BackendEnvironmentStatus,
  BackendField,
  BackendMethod,
  BackendResourcePolicy,
  BackendResourceSample,
  DrawerType,
  EffectiveFieldStatus,
  OrgMode,
  RamSample,
} from '../types'
import { groupsOf } from '../utils/roiMath'
import { buildRepairRequest, buildVerifyRequest, isDisplayedBatchAligned } from '../utils/analysisRouting'
import { STATUS_META } from '../constants/statusMeta'

const EMPTY_RESULTS: BackendAnalysisResultRow[] = []

function statusVisual(status: string) {
  const m = STATUS_META[status as EffectiveFieldStatus]
  if (m) return m
  return {
    label: BATCH_STATUS_NAMES[status] || status,
    glyph: '•',
    dot: '#818cf8',
    badgeBg: 'var(--accent-soft)',
    badgeText: 'var(--accent-text)',
  }
}

interface AnalysisWorkspaceProps {
  fields: BackendField[]
  groups: string[]
  orgMode: OrgMode
  method: BackendMethod
  projectName: string
  onProjectNameChange: (name: string) => void
  supportsRunOutput: boolean
  previewVersion?: number
  analysis: BackendAnalysisStatus | null
  viewedBatch: string
  switchingBatch?: boolean
  batchLoadError?: string | null
  onViewedBatchChange: (runId: string) => void
  onRetryLoadBatch?: () => void
  onStartBatch: (skipCompleted: boolean, outputDir: string, repair?: boolean, runId?: string) => Promise<void>
  onStopBatch: () => Promise<void>
  onVerifyBatch?: (runId?: string) => Promise<void>
  onExportExcel: (runId?: string) => Promise<void>
  onExportExcelByMouse: (runId?: string) => Promise<void>
  onOpenAnalysisOutput: (runId?: string) => Promise<void>
  resourceSample: BackendResourceSample | null
  resourcePolicy: BackendResourcePolicy | null
  ramSeries: RamSample[]
  imarisEnv: BackendEnvironmentStatus | null
  onPickImarisPath: () => Promise<void>
  onSaveImarisPath: (path: string) => Promise<void>
  onRunXtCheck: () => Promise<void>
  onOpenCalibration: () => void
  onRestoreRegistry: () => Promise<void>
  onJumpToField: (id: string) => void
  onOpenDrawer: (d: DrawerType) => void
  onToast: (msg: string) => void
  onError: (err: unknown) => void
}

const PROGRESS_STAGES: Record<string, string> = {
  cell: '细胞',
  compartment: '区室',
  engulfed: '区室内目标',
  total: '总目标',
}

const BATCH_STATUS_NAMES: Record<string, string> = {
  complete: '已完成',
  needs_repair: '需要修复',
  partial_failed: '部分失败',
  failed: '失败',
  stopped: '已停止',
  queued: '待运行',
  running: '统计中',
  retrying: '自动重试中',
  preparing: '准备中',
  releasing: '释放中',
  verifying: '核验中',
  exporting: '导出中',
  prepared: '已冻结',
}

function niceCeil(v: number, floor = 10): number {
  const m = Math.max(floor, v)
  const pow = Math.pow(10, Math.floor(Math.log10(m)))
  return Math.ceil(m / (pow / 2)) * (pow / 2)
}

/** Superset-inspired smooth SVG Sparkline with gradient area fill & endpoint dot; never synthesizes mock data */
const MiniSparkline: React.FC<{
  values: number[]
  color: string
  id: string
  threshold?: number
}> = ({ values, color, id, threshold }) => {
  if (values.length < 2) {
    return (
      <div
        className="w-full h-7 mt-1 flex items-center justify-center rounded border border-dashed text-[10px] font-mono-num"
        style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}
      >
        等待真实采样…
      </div>
    )
  }
  const ptsList = values
  const W = 132
  const H = 28
  const padX = 4
  const padY = 4
  const hi = Math.max(...ptsList, threshold ?? 0, 1) * 1.08
  const lo = Math.min(0, ...ptsList)
  const span = Math.max(1e-3, hi - lo)

  const pts = ptsList.map((v, i) => {
    const x = padX + (i / Math.max(1, ptsList.length - 1)) * (W - padX * 2)
    const y = H - padY - ((Math.min(hi, Math.max(lo, v)) - lo) / span) * (H - padY * 2)
    return { x, y }
  })
  const poly = pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')
  const area = `M${pts[0].x.toFixed(1)},${H - 2} L${pts
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(' L')} L${pts[pts.length - 1].x.toFixed(1)},${H - 2} Z`
  const last = pts[pts.length - 1]

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-7 overflow-visible mt-1">
      <defs>
        <linearGradient id={`spark-${id}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={color} stopOpacity="0.34" />
          <stop offset="100%" stopColor={color} stopOpacity="0.02" />
        </linearGradient>
      </defs>
      <path d={area} fill={`url(#spark-${id})`} />
      <polyline
        points={poly}
        fill="none"
        stroke={color}
        strokeWidth={1.85}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx={last.x} cy={last.y} r={2.8} fill={color} stroke="var(--bg-surface)" strokeWidth={1.2} />
    </svg>
  )
}

export const AnalysisWorkspace: React.FC<AnalysisWorkspaceProps> = ({
  fields,
  groups,
  orgMode,
  method,
  projectName,
  onProjectNameChange,
  supportsRunOutput,
  previewVersion = 0,
  analysis,
  viewedBatch,
  switchingBatch = false,
  batchLoadError = null,
  onViewedBatchChange,
  onRetryLoadBatch,
  onStartBatch,
  onStopBatch,
  onVerifyBatch,
  onExportExcel,
  onExportExcelByMouse,
  onOpenAnalysisOutput,
  resourceSample,
  resourcePolicy,
  ramSeries,
  imarisEnv,
  onPickImarisPath,
  onSaveImarisPath,
  onRunXtCheck,
  onOpenCalibration,
  onRestoreRegistry,
  onJumpToField,
  onOpenDrawer,
  onToast,
  onError,
}) => {
  const [runOutputDir, setRunOutputDir] = useState('')
  const [skipCompleted, setSkipCompleted] = useState(true)
  const [pathDraft, setPathDraft] = useState(imarisEnv?.imaris_install || '')
  const [xtChecking, setXtChecking] = useState(false)
  const [busyAction, setBusyAction] = useState(false)
  const [tableTab, setTableTab] = useState<'rois' | 'fields' | 'kanban'>('rois')
  const [previewFieldId, setPreviewFieldId] = useState<string>(fields[0]?.id || '')
  const [hoverPoint, setHoverPoint] = useState<{
    group: string
    mouseId: string
    meanPct: number
    cd68Ratio: number | null
    nRois: number
  } | null>(null)
  const groupSvgRef = useRef<SVGSVGElement>(null)

  useEffect(() => {
    setPathDraft(imarisEnv?.imaris_install || '')
  }, [imarisEnv?.imaris_install])

  useEffect(() => {
    if (!previewFieldId && fields.length > 0) setPreviewFieldId(fields[0].id)
  }, [fields, previewFieldId])

  const isRunning = !!analysis?.running
  const latestStatus = analysis?.latest?.status || ''
  const verifyReq = useMemo(
    () => buildVerifyRequest(analysis, viewedBatch, Boolean(switchingBatch), batchLoadError),
    [analysis, viewedBatch, switchingBatch, batchLoadError]
  )
  const repairReq = useMemo(
    () => buildRepairRequest(analysis, viewedBatch, skipCompleted, Boolean(switchingBatch), batchLoadError),
    [analysis, viewedBatch, skipCompleted, switchingBatch, batchLoadError]
  )
  const imarisFound = !!imarisEnv?.imaris_found
  const xtOk = !!imarisEnv?.xt?.xt_ok
  const calOk = !!imarisEnv?.calibration?.calibrated
  const calMismatch = imarisEnv?.calibration?.layout_matches === false
  const envReady = imarisFound && xtOk && calOk && !calMismatch

  const results = analysis?.results ?? EMPTY_RESULTS
  const validResults = useMemo(() => results.filter((r) => r.valid), [results])
  const selectedFields = fields.filter((f) => f.status === 'selected' && f.rois.some((r) => r.decision === 'keep'))
  const fileReporting = analysis?.statistical_unit
    ? analysis.statistical_unit === 'file'
    : results.length > 0
      ? results.some((r) => !r.mouse_id.trim())
      : orgMode === 'filename_order' && selectedFields.some((f) => !f.sample.mouse_id.trim())

  // KPI metrics (exact biological formulas matching backend verification)
  const kpi = useMemo(() => {
    const batchFields = analysis?.batch?.fields || []
    const doneFields = batchFields.filter((f) => f.status === 'complete').length
    const failedFields = batchFields.filter((f) => f.status === 'failed' || f.status === 'needs_repair').length
    const reusedFields = batchFields.filter((f) => f.reused).length
    const meanPct = validResults.length
      ? validResults.reduce((n, r) => n + r.percent, 0) / validResults.length
      : null
    const sumE = validResults.reduce((n, r) => n + r.engulfed_um3, 0)
    const sumT = validResults.reduce((n, r) => n + r.total_um3, 0)
    const volRatio = sumT > 0 ? (sumE / sumT) * 100 : null
    const ciRows = results.filter((r) => typeof r.cd68_iba1_ratio === 'number' && Number.isFinite(r.cd68_iba1_ratio))
    const meanCi = ciRows.length
      ? ciRows.reduce((n, r) => n + (r.cd68_iba1_ratio as number), 0) / ciRows.length
      : null
    return {
      batchFieldsCount: batchFields.length,
      verifiedFieldCount: analysis?.latest?.verification?.field_count ?? 0,
      doneFields,
      failedFields,
      reusedFields,
      validCount: validResults.length,
      totalResults: results.length,
      meanPct,
      volRatio,
      meanCi,
    }
  }, [analysis, results, validResults])

  // Mouse-level group stats & correlation (independent biological unit = mouse)
  const { groupMouseStats, allMice, pearsonR, maxPctAxis, maxRatioAxis } = useMemo(() => {
    const grouped = fileReporting ? [] : groupsOf(validResults, (r) => r.group, groups)
    const flat: {
      group: string
      mouseId: string
      meanPct: number
      cd68Ratio: number | null
      nRois: number
    }[] = []
    const outGroups: [string, typeof flat][] = []

    for (const [g, rows] of grouped) {
      const mice = groupsOf(rows, (r) => r.mouse_id).map(([m, rr]) => {
        const meanPct = rr.reduce((n, r) => n + r.percent, 0) / rr.length
        const ci = rr.filter((r) => typeof r.cd68_iba1_ratio === 'number' && Number.isFinite(r.cd68_iba1_ratio))
        const cd68Ratio = ci.length
          ? (ci.reduce((n, r) => n + (r.cd68_iba1_ratio as number), 0) / ci.length) * 100
          : null
        const item = {
          group: g,
          mouseId: m,
          meanPct: Number(meanPct.toFixed(3)),
          cd68Ratio: cd68Ratio === null ? null : Number(cd68Ratio.toFixed(2)),
          nRois: rr.length,
        }
        flat.push(item)
        return item
      })
      outGroups.push([g, mice])
    }

    const corrPairs = flat.filter((p) => p.cd68Ratio !== null) as {
      group: string
      mouseId: string
      meanPct: number
      cd68Ratio: number
      nRois: number
    }[]

    let r = 0
    if (corrPairs.length >= 2) {
      const mx = corrPairs.reduce((a, b) => a + b.cd68Ratio, 0) / corrPairs.length
      const my = corrPairs.reduce((a, b) => a + b.meanPct, 0) / corrPairs.length
      let num = 0
      let dx = 0
      let dy = 0
      for (const p of corrPairs) {
        num += (p.cd68Ratio - mx) * (p.meanPct - my)
        dx += (p.cd68Ratio - mx) ** 2
        dy += (p.meanPct - my) ** 2
      }
      r = dx > 0 && dy > 0 ? num / Math.sqrt(dx * dy) : 0
    }

    const maxP = niceCeil(Math.max(1, ...flat.map((m) => m.meanPct)), 10)
    const maxR = niceCeil(Math.max(1, ...corrPairs.map((m) => m.cd68Ratio)), 10)

    return {
      groupMouseStats: outGroups,
      allMice: corrPairs,
      pearsonR: r,
      maxPctAxis: maxP,
      maxRatioAxis: maxR,
    }
  }, [validResults, groups, fileReporting])

  const groupColors = ['#10b981', '#f59e0b', '#8b5cf6', '#38bdf8', '#f43f5e', '#14b8a6']
  const colorOfGroup = (g: string) => {
    const idx = groupMouseStats.findIndex(([name]) => name === g)
    return groupColors[Math.max(0, idx) % groupColors.length]
  }

  const downloadGroupChartSvg = () => {
    const svg = groupSvgRef.current
    if (!svg) return
    const clone = svg.cloneNode(true) as SVGSVGElement
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    const blob = new Blob([clone.outerHTML], { type: 'image/svg+xml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${projectName || 'MOAB2'}_mouse_means.svg`
    a.click()
    URL.revokeObjectURL(url)
    onToast('已导出高清矢量图 (.svg)')
  }

  // Build hero status message mirroring backend exact state
  const statusHeadline = useMemo(() => {
    if (isRunning) {
      let s = analysis?.stage || '正在执行原生 Imaris 10.1 串联建面与 HDF5 + SHA-256 核验…'
      if (analysis?.progress?.roi) {
        s += ` · ${analysis.progress.roi} / ${
          PROGRESS_STAGES[analysis.progress.stage || ''] || analysis.progress.event || ''
        }`
      }
      return s
    }
    if (latestStatus === 'complete') return '最新批次已完成并通过保存回读与 SHA-256 核验'
    if (latestStatus === 'needs_repair') return '检测到批次需要修复（部分核验记录或独立 .ims 交付不完整）'
    if (latestStatus === 'partial_failed') return '部分视野已完成并保留检查点，存在失败视野（点击“开始/继续”将仅重跑失败视野）'
    if (latestStatus === 'failed') return '批次执行停止，检查点与已核验视野已保留'
    if (latestStatus === 'stopped') return '已安全停止，可随时继续执行剩余视野'
    if (latestStatus === 'queued') return '选区已冻结，等待启动 Imaris 统计'
    if (!envReady) return '本机环境尚未全部通过验证：请完成下方 Imaris 路径 / XT 自检 / Unify 校准'
    return '就绪 · 本机 Imaris 10.1 环境已验证，可启动批量统计'
  }, [isRunning, analysis, latestStatus, envReady])

  const statusNotices = useMemo(() => {
    const list: { tone: 'warn' | 'danger' | 'info'; text: string }[] = []
    if (analysis?.matches_current_selection === false) {
      list.push({ tone: 'info', text: '当前选区已有修改，下方显示的是该历史/已冻结批次的结果。' })
    }
    if (analysis?.error || analysis?.latest?.error) {
      list.push({ tone: 'danger', text: String(analysis.error || analysis.latest?.error) })
    }
    if (Array.isArray(analysis?.latest?.damaged_fields) && analysis.latest.damaged_fields.length > 0) {
      const names = analysis.latest.damaged_fields
        .map((d) => d.image || d.id)
        .filter(Boolean)
        .join('、')
      if (names) {
        list.push({
          tone: 'danger',
          text: `检测到 ${analysis.latest.damaged_fields.length} 个视野的主 IMS 或核验记录受损：${names}（其余完好视野检查点将自动保留）`,
        })
      }
    }
    if (analysis?.batch?.resource_stop_reason?.length) {
      list.push({ tone: 'danger', text: analysis.batch.resource_stop_reason.join('；') })
    }
    if (Array.isArray(analysis?.source_errors) && analysis.source_errors.length > 0) {
      for (const se of analysis.source_errors) {
        const label = se.source ? se.source.split(/[\\/]/).pop() || se.source : se.id || '源文件'
        list.push({ tone: 'danger', text: `源文件异常（${label}）：${se.error}` })
      }
    }
    if (analysis?.batch?.skipped_completed?.length) {
      list.push({
        tone: 'info',
        text: `本次已自动跳过 ${analysis.batch.skipped_completed.length} 个此前已核验完成的视野（原图 SHA-256 严格一致）。`,
      })
    } else if (analysis?.completed_sources?.length && !isRunning) {
      list.push({
        tone: 'info',
        text: `检测到当前选区中有 ${analysis.completed_sources.length} 个视野此前已核验出数（勾选“跳过已核验视野”将自动跳过）。`,
      })
    }
    if (analysis?.sample_review_pending_fields) {
      list.push({
        tone: 'warn',
        text: `当前有 ${analysis.sample_review_pending_fields} 个待核对视野，新统计不会纳入这些视野（选区保留）。`,
      })
    }
    return list
  }, [analysis, isRunning])

  const previewField =
    fields.find((f) => f.id === previewFieldId) ||
    fields.find((f) => f.name === results[0]?.image) ||
    fields[0] ||
    null

  const fieldQueueRows = analysis?.batch?.fields || analysis?.field_states || []
  const alignedBatch = isDisplayedBatchAligned(
    analysis,
    viewedBatch,
    Boolean(switchingBatch),
    batchLoadError
  )
  const canExportExcel = !isRunning && latestStatus === 'complete' && alignedBatch
  const canOpenOutput = Boolean(analysis?.latest?.run_dir) && alignedBatch
  const imarisRam = resourceSample?.imaris_ram_gb ?? 0
  const maxImarisRam = resourcePolicy?.max_imaris_ram_gb ?? 10
  const availRam = resourceSample?.available_ram_gb ?? imarisEnv?.system.available_ram_gb ?? 0

  return (
    <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: 'var(--accent-text)' }}>
            IMARIS 10.1 DEPLOYMENT & TELEMETRY COMMAND CENTER
          </div>
          <h2 className="text-[20px] font-semibold tracking-tight mt-0.5">
            原生 Imaris 统计与本机环境指挥台
          </h2>
        </div>
        <div className="flex items-center gap-2 text-[12px]">
          <span style={{ color: 'var(--text-muted)' }}>批次记录</span>
          <select
            value={viewedBatch}
            onChange={(e) => onViewedBatchChange(e.target.value)}
            className="h-8 px-2.5 rounded-lg border outline-none font-mono-num"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
          >
            <option value="">最新批次</option>
            {(analysis?.history || []).map((h) => (
              <option key={h.id} value={h.id}>
                {h.id} · {BATCH_STATUS_NAMES[h.status] || h.status}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Hero Run Console */}
      <div
        className="p-4 rounded-xl border space-y-3"
        style={{
          background: 'var(--bg-surface)',
          borderColor:
            isRunning
              ? 'var(--accent)'
              : latestStatus === 'needs_repair' || latestStatus === 'failed' || latestStatus === 'partial_failed'
              ? 'var(--danger)'
              : !envReady
              ? 'var(--warn)'
              : 'var(--border-hairline)',
          boxShadow: 'var(--shadow-sm)',
        }}
      >
        <div className="flex flex-wrap lg:flex-nowrap items-center justify-between gap-4">
          <div className="flex items-center gap-3 min-w-0 flex-1">
            <div
              className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${
                isRunning ? 'animate-pulse' : ''
              }`}
              style={{
                background: isRunning
                  ? 'var(--accent-soft)'
                  : latestStatus === 'needs_repair' || latestStatus === 'failed' || latestStatus === 'partial_failed'
                  ? 'var(--danger-soft)'
                  : envReady
                  ? 'var(--ok-soft)'
                  : 'var(--warn-soft)',
                color: isRunning
                  ? 'var(--accent-text)'
                  : latestStatus === 'needs_repair' || latestStatus === 'failed' || latestStatus === 'partial_failed'
                  ? 'var(--danger)'
                  : envReady
                  ? 'var(--ok)'
                  : 'var(--warn)',
              }}
            >
              {latestStatus === 'needs_repair' ? (
                <Wrench className="w-5 h-5" />
              ) : envReady ? (
                <Activity className="w-5 h-5" />
              ) : (
                <AlertTriangle className="w-5 h-5" />
              )}
            </div>
            <div className="min-w-0">
              <div className="text-[14px] font-semibold">{statusHeadline}</div>
              <div className="text-[11.5px] font-mono-num truncate mt-0.5" style={{ color: 'var(--text-muted)' }}>
                {analysis?.latest?.run_dir
                  ? `批次目录：${analysis.latest.run_dir}`
                  : '尚无已运行批次目录 · 首次启动时将自动冻结选区并校验原图 SHA-256'}
              </div>
              {isRunning && (
                <div
                  className="inline-flex items-center gap-1.5 mt-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-medium"
                  style={{ background: 'var(--ok-soft)', color: 'var(--ok)' }}
                >
                  <ShieldCheck className="w-3.5 h-3.5 shrink-0" />
                  已开启系统防睡眠与防熄屏保护 · 跑批期间请勿手动按 Win+L 锁屏、最小化或拖拽缩放 Imaris 窗口
                </div>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {isRunning ? (
              <button
                disabled={busyAction}
                onClick={() => onStopBatch().catch(onError)}
                className="flex items-center gap-1.5 px-4 h-9 rounded-lg text-[12.5px] font-medium text-white"
                style={{ background: 'var(--danger)' }}
              >
                <Square className="w-3.5 h-3.5 fill-current" />
                安全停止
              </button>
            ) : (
              <>
                {onVerifyBatch && analysis?.latest?.id && (
                  <button
                    disabled={busyAction || Boolean(switchingBatch) || !verifyReq}
                    onClick={async () => {
                      if (!verifyReq) return
                      setBusyAction(true)
                      try {
                        await onVerifyBatch(verifyReq.runId)
                      } catch (e) {
                        onError(e)
                      } finally {
                        setBusyAction(false)
                      }
                    }}
                    title={
                      switchingBatch
                        ? '正在加载所选批次状态…'
                        : !verifyReq
                        ? '所选历史批次尚未成功加载，请重试加载或切回已展示批次'
                        : `对批次 ${verifyReq.runId} 主动执行深度核验`
                    }
                    className="flex items-center gap-1.5 px-3.5 h-9 rounded-lg text-[12px] font-medium border transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-45"
                    style={{
                      background: 'var(--bg-surface)',
                      borderColor: 'var(--border-strong)',
                      color: 'var(--text-primary)',
                    }}
                  >
                    <ShieldCheck className="w-3.5 h-3.5" />
                    核验完整性
                  </button>
                )}
                {latestStatus === 'needs_repair' && analysis?.latest?.repairable && (
                  <button
                    disabled={busyAction || Boolean(switchingBatch) || !repairReq}
                    onClick={async () => {
                      if (!repairReq) return
                      setBusyAction(true)
                      try {
                        await onStartBatch(
                          repairReq.skipCompleted,
                          repairReq.outputDir,
                          true,
                          repairReq.runId
                        )
                      } catch (e) {
                        onError(e)
                      } finally {
                        setBusyAction(false)
                      }
                    }}
                    title={
                      switchingBatch
                        ? '正在加载所选批次状态…'
                        : repairReq
                        ? `目标批次：${repairReq.runId}`
                        : '未识别到可修复批次 ID'
                    }
                    className="flex items-center gap-1.5 px-4 h-9 rounded-lg text-[12.5px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-45"
                    style={{ background: 'var(--danger)' }}
                  >
                    <Wrench className="w-3.5 h-3.5" />
                    {analysis?.latest?.delivery_only ? '仅重建交付文件（无需 Imaris）' : '修复受损视野并重建交付'}
                  </button>
                )}
                <button
                  disabled={busyAction || Boolean(viewedBatch)}
                  onClick={async () => {
                    setBusyAction(true)
                    try {
                      await onStartBatch(skipCompleted, runOutputDir.trim())
                    } catch (e) {
                      onError(e)
                    } finally {
                      setBusyAction(false)
                    }
                  }}
                  title={viewedBatch ? '请切换回“最新批次”后再启动统计' : undefined}
                  className="flex items-center gap-1.5 px-4 h-9 rounded-lg text-[12.5px] font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-45"
                  style={{ background: 'var(--accent)' }}
                >
                  <Play className="w-3.5 h-3.5 fill-current" />
                  开始统计 / 继续
                </button>
              </>
            )}
          </div>
        </div>

        {batchLoadError && (
          <div
            className="px-3.5 py-2.5 rounded-lg text-[12px] border flex flex-wrap items-center justify-between gap-2"
            style={{
              background: 'var(--danger-soft)',
              borderColor: 'rgba(239,68,68,0.38)',
              color: 'var(--danger)',
            }}
          >
            <span>
              未能加载所选批次（{viewedBatch || '最新批次'}）：{batchLoadError}。为防止操作目标错位，已暂停核验与修复按钮。
            </span>
            {onRetryLoadBatch && (
              <button
                onClick={onRetryLoadBatch}
                className="px-3 h-7 rounded-md text-[11.5px] font-medium text-white shrink-0"
                style={{ background: 'var(--danger)' }}
              >
                重试加载该批次
              </button>
            )}
          </div>
        )}

        {statusNotices.length > 0 && (
          <div className="space-y-1.5">
            {statusNotices.map((n, i) => (
              <div
                key={i}
                className="px-3 py-2 rounded-lg text-[12px] border whitespace-pre-wrap"
                style={{
                  background:
                    n.tone === 'danger'
                      ? 'var(--danger-soft)'
                      : n.tone === 'warn'
                      ? 'var(--warn-soft)'
                      : 'var(--bg-subtle)',
                  borderColor:
                    n.tone === 'danger'
                      ? 'rgba(239,68,68,0.3)'
                      : n.tone === 'warn'
                      ? 'rgba(245,158,11,0.3)'
                      : 'var(--border-hairline)',
                  color:
                    n.tone === 'danger'
                      ? 'var(--danger)'
                      : n.tone === 'warn'
                      ? 'var(--warn)'
                      : 'var(--text-secondary)',
                }}
              >
                {n.text}
              </div>
            ))}
          </div>
        )}

        {/* Batch inputs row */}
        <div
          className="pt-3 border-t flex flex-wrap items-center gap-2.5 text-[12px]"
          style={{ borderColor: 'var(--border-hairline)' }}
        >
          <input
            value={projectName}
            onChange={(e) => onProjectNameChange(e.target.value)}
            placeholder="项目名称（可选，如 MOAB2_Batch1）"
            className="h-8 w-44 px-2.5 rounded-lg border font-mono-num outline-none"
            style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
          />
          {supportsRunOutput && (
            <input
              value={runOutputDir}
              onChange={(e) => setRunOutputDir(e.target.value)}
              placeholder="本次独立输出目录（可选，留空走默认目录）"
              className="h-8 flex-1 min-w-[220px] px-2.5 rounded-lg border font-mono-num outline-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
          )}
          <label
            className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border cursor-pointer shrink-0"
            style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
          >
            <input
              type="checkbox"
              checked={skipCompleted}
              onChange={(e) => setSkipCompleted(e.target.checked)}
            />
            跳过已核验视野
          </label>
        </div>
      </div>

      {/* ================= Full 3-Step Lab PC Verification & Calibration Center ================= */}
      <div
        className="p-4 rounded-xl border space-y-3.5"
        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2.5">
            <h3 className="text-[14px] font-semibold flex items-center gap-2">
              <MonitorSmartphone className="w-4 h-4 text-indigo-500" />
              Imaris 10.1 本机环境部署与校准（新电脑 / 换屏必检）
            </h3>
            {imarisEnv && (
              <span
                className="px-2 py-0.5 rounded-full text-[11px] font-mono-num"
                style={{ background: 'var(--bg-subtle)', color: 'var(--text-secondary)' }}
              >
                本机内存 {imarisEnv.system.total_ram_gb} GB · 推荐
                {imarisEnv.system.recommended_preset === 'low_ram_8gb' ? ' 8 GB 低配预设' : ' 工作站预设'}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5 text-[11.5px]">
            <button
              onClick={() => onOpenDrawer('resources')}
              className="flex items-center gap-1 px-2.5 h-7 rounded-md border hover:bg-[var(--bg-hover)]"
              style={{ borderColor: 'var(--border-hairline)' }}
            >
              <Sliders className="w-3 h-3" />
              资源限额
            </button>
            <button
              disabled={!imarisEnv?.registry_backup_exists || isRunning}
              onClick={() => onRestoreRegistry().catch(onError)}
              className="flex items-center gap-1 px-2.5 h-7 rounded-md border disabled:opacity-40 hover:bg-[var(--bg-hover)]"
              style={{ borderColor: 'var(--border-hairline)' }}
            >
              <RotateCcw className="w-3 h-3" />
              恢复原 Imaris 缓存设置
            </button>
          </div>
        </div>

        {/* 3 Actionable Setup Steps Grid */}
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
          {/* Step 1: Imaris 10.1 Install Directory */}
          <div
            className="p-3.5 rounded-xl border flex flex-col justify-between gap-3"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: imarisFound ? 'var(--border-hairline)' : 'rgba(239,68,68,0.45)',
            }}
          >
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold">① Imaris 10.1 安装目录</span>
                <span
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium"
                  style={{
                    background: imarisFound ? 'var(--ok-soft)' : 'var(--danger-soft)',
                    color: imarisFound ? 'var(--ok)' : 'var(--danger)',
                  }}
                >
                  {imarisFound ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
                  {imarisFound ? '已识别' : '未配置'}
                </span>
              </div>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                选择包含 <code className="font-mono-num">Imaris.exe</code> 的安装文件夹
              </p>
              <input
                value={pathDraft}
                onChange={(e) => setPathDraft(e.target.value)}
                placeholder="C:\Program Files\Bitplane\Imaris 10.1.0"
                className="w-full h-8 px-2.5 rounded-lg border text-[11.5px] font-mono-num outline-none"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
              />
            </div>
            <div className="flex items-center gap-1.5">
              <button
                disabled={isRunning}
                onClick={() => onPickImarisPath().catch(onError)}
                className="flex-1 flex items-center justify-center gap-1.5 h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-50"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
              >
                <FolderSearch className="w-3.5 h-3.5" />
                浏览目录
              </button>
              <button
                disabled={isRunning}
                onClick={() => onSaveImarisPath(pathDraft).catch(onError)}
                className="px-3 h-8 rounded-lg text-[12px] font-medium text-white disabled:opacity-50"
                style={{ background: 'var(--accent)' }}
              >
                应用路径
              </button>
            </div>
          </div>

          {/* Step 2: ImarisXT License & API Check */}
          <div
            className="p-3.5 rounded-xl border flex flex-col justify-between gap-3"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: xtOk ? 'var(--border-hairline)' : 'rgba(245,158,11,0.45)',
            }}
          >
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold">② ImarisXT 通信自检</span>
                <span
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium"
                  style={{
                    background: xtOk ? 'var(--ok-soft)' : 'var(--warn-soft)',
                    color: xtOk ? 'var(--ok)' : 'var(--warn)',
                  }}
                >
                  {xtOk ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
                  {xtOk ? '通信通过' : '待自检'}
                </span>
              </div>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                实测本机 Python 3.7 与 ImarisXT 授权接口连接，确认可读写 Surface 对象。
              </p>
              {imarisEnv?.python37 && (
                <p className="text-[11px] break-all" style={{ color: imarisEnv.python37_found ? 'var(--text-muted)' : 'var(--danger)' }}>
                  Python 3.7 · {imarisEnv.python37}
                  {!imarisEnv.python37_found && '（文件缺失。请设置 MOAB2_PYTHON37 或补齐便携运行时，再重启工具。）'}
                </p>
              )}
              <div
                className="p-2 rounded-lg border text-[11px] font-mono-num break-all"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
              >
                {xtOk ? (
                  <span style={{ color: 'var(--ok)' }}>
                    ✓ {imarisEnv?.xt.version || 'Imaris 10.1'}
                    {imarisEnv?.xt.checked_at ? ` · ${imarisEnv.xt.checked_at.replace('T', ' ').slice(5, 16)}` : ''}
                  </span>
                ) : imarisEnv?.xt.error ? (
                  <span style={{ color: 'var(--danger)' }}>✕ {imarisEnv.xt.error.slice(0, 120)}</span>
                ) : (
                  <span style={{ color: 'var(--text-muted)' }}>尚未在本机运行 XT 接口自检</span>
                )}
              </div>
            </div>
            <button
              disabled={xtChecking || isRunning}
              onClick={async () => {
                setXtChecking(true)
                try {
                  await onRunXtCheck()
                } catch (e) {
                  onError(e)
                } finally {
                  setXtChecking(false)
                }
              }}
              className="w-full flex items-center justify-center gap-1.5 h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-60"
              style={{
                background: xtOk ? 'var(--bg-surface)' : 'var(--accent)',
                borderColor: xtOk ? 'var(--border-hairline)' : 'var(--accent)',
                color: xtOk ? 'var(--text-primary)' : '#fff',
              }}
            >
              {xtChecking ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PlugZap className="w-3.5 h-3.5" />}
              {xtChecking ? '正在探测 ImarisXT 接口…' : '执行 ImarisXT 自检'}
            </button>
          </div>

          {/* Step 3: Edit / Unify Calibration */}
          <div
            className="p-3.5 rounded-xl border flex flex-col justify-between gap-3"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: calOk && !calMismatch ? 'var(--border-hairline)' : 'rgba(245,158,11,0.45)',
            }}
          >
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-[12.5px] font-semibold">③ Edit / Unify 按钮校准</span>
                <span
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium"
                  style={{
                    background: calOk && !calMismatch ? 'var(--ok-soft)' : 'var(--warn-soft)',
                    color: calOk && !calMismatch ? 'var(--ok)' : 'var(--warn)',
                  }}
                >
                  {calOk && !calMismatch ? <CheckCircle2 className="w-3 h-3" /> : <AlertTriangle className="w-3 h-3" />}
                  {!calOk ? '未校准' : calMismatch ? 'DPI/尺寸变更' : '2→1 已实测'}
                </span>
              </div>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                新电脑或更改屏幕缩放后，在实景截图中点两下定位 Edit 铅笔与 Unify 按钮并做 2→1 实测。
              </p>
              <div
                className="p-2 rounded-lg border text-[11px] font-mono-num"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
              >
                {calOk ? (
                  <span style={{ color: calMismatch ? 'var(--warn)' : 'var(--ok)' }}>
                    {imarisEnv?.calibration.client_size?.join('×') || '—'} · {imarisEnv?.calibration.dpi ?? '—'} DPI
                    {imarisEnv?.calibration.imaris_version ? ` · ${imarisEnv.calibration.imaris_version}` : ''}
                    {calMismatch ? '（当前窗口/版本不匹配，请重校准）' : ''}
                  </span>
                ) : (
                  <span style={{ color: 'var(--text-muted)' }}>尚未校准本机按钮坐标（首次必做）</span>
                )}
              </div>
            </div>
            <button
              disabled={isRunning}
              onClick={onOpenCalibration}
              className="w-full flex items-center justify-center gap-1.5 h-8 rounded-lg text-[12px] font-medium text-white disabled:opacity-50"
              style={{ background: 'var(--accent)' }}
            >
              <Crosshair className="w-3.5 h-3.5" />
              {calOk ? '重新校准 Edit / Unify' : '启动点选校准向导'}
            </button>
          </div>
        </div>
      </div>

      {/* 6 Real Biological & Telemetry KPI Cards with Superset Sparklines & Plane Cycles Segmented Progress */}
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
        {/* Card 1: Field Progress + Segmented Progress Bar */}
        {(() => {
          const totalF = Math.max(1, kpi.batchFieldsCount || fields.length || 1)
          const doneF = kpi.batchFieldsCount ? kpi.doneFields : kpi.verifiedFieldCount
          const failF = kpi.failedFields
          const restF = Math.max(0, totalF - doneF - failF)
          return (
            <div
              className="p-3.5 rounded-xl border flex flex-col justify-between gap-1.5"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                  视野进度
                </span>
                <span
                  className="px-1.5 py-0.2 rounded text-[10px] font-mono-num font-semibold"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                >
                  {Math.round((doneF / totalF) * 100)}%
                </span>
              </div>
              <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#6366f1' }}>
                {kpi.batchFieldsCount ? `${kpi.doneFields}/${kpi.batchFieldsCount}` : `${kpi.verifiedFieldCount}/${fields.length}`}
              </div>
              <div className="space-y-1 mt-1">
                <div className="h-2 w-full rounded-full overflow-hidden flex gap-0.5 bg-slate-500/15">
                  <div style={{ width: `${(doneF / totalF) * 100}%`, background: '#10b981' }} className="h-full" />
                  <div style={{ width: `${(restF / totalF) * 100}%`, background: '#6366f1' }} className="h-full" />
                  {failF > 0 && (
                    <div style={{ width: `${(failF / totalF) * 100}%`, background: '#ef4444' }} className="h-full" />
                  )}
                </div>
                <div className="text-[10px] truncate" style={{ color: 'var(--text-muted)' }}>
                  {kpi.batchFieldsCount ? `${kpi.failedFields} 失败/修 · ${kpi.reusedFields} 复用` : `${doneF} 已核验 · ${restF} 待跑`}
                </div>
              </div>
            </div>
          )
        })()}

        {/* Card 2: Valid ROIs + Segmented Bar */}
        {(() => {
          const projectRois = fields.reduce((acc, f) => acc + f.rois.length, 0)
          const totR = Math.max(1, kpi.totalResults || projectRois || 1)
          const valR = kpi.totalResults ? kpi.validCount : fields.reduce((acc, f) => acc + f.rois.filter((r) => r.decision === 'keep').length, 0)
          return (
            <div
              className="p-3.5 rounded-xl border flex flex-col justify-between gap-1.5"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                  有效 ROI
                </span>
                <span
                  className="px-1.5 py-0.2 rounded text-[10px] font-mono-num font-semibold"
                  style={{ background: 'var(--ok-soft)', color: 'var(--ok)' }}
                >
                  HDF5 核验
                </span>
              </div>
              <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#10b981' }}>
                {kpi.totalResults ? `${kpi.validCount}/${kpi.totalResults}` : `${valR}/${projectRois}`}
              </div>
              <div className="space-y-1 mt-1">
                <div className="h-2 w-full rounded-full overflow-hidden flex gap-0.5 bg-slate-500/15">
                  <div style={{ width: `${(valR / totR) * 100}%`, background: '#10b981' }} className="h-full" />
                </div>
                <div className="text-[10px] truncate" style={{ color: 'var(--text-muted)' }}>
                  {kpi.totalResults - kpi.validCount > 0
                    ? `${kpi.totalResults - kpi.validCount} 个分母为 0 记无效`
                    : '100% 原始像素闭区间'}
                </div>
              </div>
            </div>
          )
        })()}

        {/* Card 3: Mice Units + Group Distribution Segmented Bar */}
        {(() => {
          const miceSet = new Set(
            results.length
              ? results.filter((r) => r.mouse_id).map((r) => `${r.group}/${r.mouse_id}`)
              : fields.filter((f) => f.sample.mouse_id).map((f) => `${f.sample.group}/${f.sample.mouse_id}`)
          )
          const groupCounts = groups.map((g) => ({
            g,
            c: fields.filter((f) => f.sample.group === g).length,
          }))
          const totG = Math.max(1, groupCounts.reduce((a, b) => a + b.c, 0))
          return (
            <div
              className="p-3.5 rounded-xl border flex flex-col justify-between gap-1.5"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                  {fileReporting ? '文件汇总' : '小鼠单位'}
                </span>
                <span className="text-[10px] font-mono-num" style={{ color: 'var(--text-muted)' }}>
                  {groups.length} 实验组
                </span>
              </div>
              <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#38bdf8' }}>
                {fileReporting ? (kpi.verifiedFieldCount || kpi.batchFieldsCount || selectedFields.length) : miceSet.size}
              </div>
              <div className="space-y-1 mt-1">
                <div className="h-2 w-full rounded-full overflow-hidden flex gap-0.5 bg-slate-500/15">
                  {groupCounts.map((gc, i) => (
                    <div
                      key={gc.g}
                      style={{
                        width: `${(gc.c / totG) * 100}%`,
                        background: groupColors[i % groupColors.length],
                      }}
                      className="h-full"
                      title={`${gc.g}: ${gc.c} 视野`}
                    />
                  ))}
                </div>
                <div className="text-[10px] truncate" style={{ color: 'var(--text-muted)' }}>
                  {fileReporting ? '批次含动物身份未指定的文件' : '独立生物重复统计单元'}
                </div>
              </div>
            </div>
          )
        })()}

        {/* Card 4: ROI Mean % + Superset Sparkline */}
        <div
          className="p-3.5 rounded-xl border flex flex-col justify-between gap-1"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
            ROI 百分比均值
          </div>
          <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#10b981' }}>
            {kpi.meanPct === null ? '—' : `${kpi.meanPct.toFixed(2)}%`}
          </div>
          <MiniSparkline
            values={validResults.slice(-10).map((r) => r.percent)}
            color="#10b981"
            id="mean-pct"
          />
          <div className="text-[10px] truncate" style={{ color: 'var(--text-muted)' }}>
            有效 ROI 算术均值趋势
          </div>
        </div>

        {/* Card 5: Volume Weighted Ratio + Superset Sparkline */}
        <div
          className="p-3.5 rounded-xl border flex flex-col justify-between gap-1"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
            体积合计比
          </div>
          <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#8b5cf6' }}>
            {kpi.volRatio === null ? '—' : `${kpi.volRatio.toFixed(2)}%`}
          </div>
          <MiniSparkline
            values={validResults.slice(-10).map((r) => r.engulfed_um3)}
            color="#8b5cf6"
            id="vol-ratio"
          />
          <div className="text-[10px] truncate" style={{ color: 'var(--text-muted)' }}>
            Σ engulfed / Σ total
          </div>
        </div>

        {/* Card 6: CD68 / IBA1 Mean + Live RAM Sparkline */}
        <div
          className="p-3.5 rounded-xl border flex flex-col justify-between gap-1"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
            CD68 / IBA1 均值
          </div>
          <div className="text-[20px] font-semibold font-mono-num" style={{ color: '#f59e0b' }}>
            {kpi.meanCi === null ? '—' : kpi.meanCi.toFixed(4)}
          </div>
          <MiniSparkline
            values={ramSeries.map((s) => s.imarisGb)}
            color="#f59e0b"
            id="cd68-ram"
            threshold={maxImarisRam}
          />
          <div className="text-[10px] truncate font-mono-num" style={{ color: 'var(--text-muted)' }}>
            Imaris RAM {imarisRam.toFixed(1)}G / {maxImarisRam}G
          </div>
        </div>
      </div>

      {/* 3-Column Multi-Dimensional Scientific Charts (100% Real Data) */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        {!fileReporting && <>
        {/* Chart 1: Group Mouse Means Box + Beeswarm */}
        <div
          className="p-4 rounded-xl border flex flex-col justify-between"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-start justify-between gap-2 mb-2">
            <div>
              <h3 className="text-[13px] font-semibold">按组小鼠均值分布 · {method.roles.target.protein} (%)</h3>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                {hoverPoint
                  ? `${hoverPoint.group} · ${hoverPoint.mouseId}：${hoverPoint.meanPct.toFixed(2)}%（${hoverPoint.nRois} ROI）`
                  : '悬停散点看鼠明细 · 可导出论文矢量图'}
              </p>
            </div>
            <button
              disabled={groupMouseStats.length === 0}
              onClick={downloadGroupChartSvg}
              className="flex items-center gap-1 px-2 py-1 rounded-md border text-[11px] font-medium shrink-0 hover:bg-[var(--bg-hover)] disabled:opacity-40"
              style={{ borderColor: 'var(--border-hairline)', color: 'var(--accent-text)' }}
            >
              <Download className="w-3 h-3" />
              导出 SVG
            </button>
          </div>

          {groupMouseStats.length === 0 ? (
            <div className="h-48 flex items-center justify-center text-[12px] text-center" style={{ color: 'var(--text-muted)' }}>
              完成统计核验后自动绘制每组独立小鼠均值分布
            </div>
          ) : (
            <svg ref={groupSvgRef} viewBox="0 0 380 205" className="w-full h-48 overflow-visible">
              {[0, 0.25, 0.5, 0.75, 1].map((frac) => {
                const tick = maxPctAxis * frac
                const y = 170 - frac * 145
                return (
                  <g key={frac}>
                    <line x1={38} x2={365} y1={y} y2={y} stroke="var(--border-hairline)" strokeDasharray="3 3" />
                    <text x={32} y={y + 3.5} textAnchor="end" fontSize={9.5} fill="var(--text-muted)" className="font-mono-num">
                      {Number(tick.toFixed(1))}%
                    </text>
                  </g>
                )
              })}
              {groupMouseStats.map(([group, mice], gi) => {
                const colW = 320 / Math.max(1, groupMouseStats.length)
                const cx = 42 + colW * gi + colW / 2
                const color = groupColors[gi % groupColors.length]
                const vals = mice.map((m) => m.meanPct)
                const minV = Math.min(...vals)
                const maxV = Math.max(...vals)
                const meanV = vals.reduce((a, b) => a + b, 0) / vals.length
                const yTop = 170 - (maxV / maxPctAxis) * 145
                const yBot = 170 - (minV / maxPctAxis) * 145
                const yMean = 170 - (meanV / maxPctAxis) * 145

                return (
                  <g key={group}>
                    <rect
                      x={cx - Math.min(22, colW * 0.28)}
                      y={yTop - 4}
                      width={Math.min(44, colW * 0.56)}
                      height={Math.max(10, yBot - yTop + 8)}
                      rx={4}
                      fill={color}
                      fillOpacity={0.14}
                      stroke={color}
                      strokeWidth={1.2}
                    />
                    <line
                      x1={cx - Math.min(26, colW * 0.34)}
                      x2={cx + Math.min(26, colW * 0.34)}
                      y1={yMean}
                      y2={yMean}
                      stroke={color}
                      strokeWidth={2.5}
                      strokeLinecap="round"
                    />
                    {mice.map((m, mi) => {
                      const offset = mice.length > 1 ? (mi - (mice.length - 1) / 2) * Math.min(16, (colW * 0.45) / mice.length) : 0
                      const py = 170 - (m.meanPct / maxPctAxis) * 145
                      return (
                        <circle
                          key={m.mouseId}
                          cx={cx + offset}
                          cy={py}
                          r={5.5}
                          fill={color}
                          stroke="var(--bg-surface)"
                          strokeWidth={1.8}
                          className="cursor-pointer"
                          onMouseEnter={() => setHoverPoint(m)}
                          onMouseLeave={() => setHoverPoint(null)}
                        />
                      )
                    })}
                    <text x={cx} y={189} textAnchor="middle" fontSize={10.5} fontWeight={600} fill="var(--text-primary)">
                      {group} ({meanV.toFixed(1)}%)
                    </text>
                    <text x={cx} y={201} textAnchor="middle" fontSize={9.5} fill="var(--text-muted)">
                      n = {mice.length} 鼠
                    </text>
                  </g>
                )
              })}
            </svg>
          )}
        </div>

        {/* Chart 2: CD68/IBA1 vs MOAB2 Correlation */}
        <div
          className="p-4 rounded-xl border flex flex-col justify-between"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-start justify-between mb-2">
            <div>
              <h3 className="text-[13px] font-semibold">
                {method.roles.compartment.protein}/{method.roles.cell.protein} vs {method.roles.target.protein} 相关性
              </h3>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                按独立小鼠点对 · 溶酶体占比与吞噬效率关联
              </p>
            </div>
            <span
              className="px-2 py-0.5 rounded-md font-mono-num text-[11px] font-semibold"
              style={{ background: 'var(--ok-soft)', color: 'var(--ok)' }}
            >
              {allMice.length >= 2 ? `r = ${pearsonR.toFixed(2)}` : 'r = —'}
            </span>
          </div>

          {allMice.length === 0 ? (
            <div className="h-48 flex items-center justify-center text-[12px] text-center" style={{ color: 'var(--text-muted)' }}>
              完成含 CD68/IBA1 比值的统计后自动绘制相关性散点图
            </div>
          ) : (
            <svg viewBox="0 0 360 205" className="w-full h-48 overflow-visible">
              <line x1={38} y1={170} x2={345} y2={170} stroke="var(--border-strong)" />
              <line x1={38} y1={20} x2={38} y2={170} stroke="var(--border-strong)" />
              {allMice.map((m) => {
                const px = 38 + Math.min(1, m.cd68Ratio / maxRatioAxis) * 300
                const py = 170 - Math.min(1, m.meanPct / maxPctAxis) * 145
                const c = colorOfGroup(m.group)
                return (
                  <circle
                    key={`${m.group}-${m.mouseId}`}
                    cx={px}
                    cy={py}
                    r={6}
                    fill={c}
                    fillOpacity={0.9}
                    stroke="var(--bg-surface)"
                    strokeWidth={1.8}
                    className="cursor-pointer"
                    onMouseEnter={() => setHoverPoint(m)}
                    onMouseLeave={() => setHoverPoint(null)}
                  />
                )
              })}
              <text x={190} y={194} textAnchor="middle" fontSize={10.5} fill="var(--text-muted)">
                {method.roles.compartment.protein} / {method.roles.cell.protein} 体积比 (%)
              </text>
            </svg>
          )}
        </div>

        </>}
        {/* Chart 3: Real Live Imaris RAM vs Available RAM Telemetry */}
        <div
          className="p-4 rounded-xl border flex flex-col justify-between"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-start justify-between mb-2">
            <div>
              <h3 className="text-[13px] font-semibold">Imaris 内存 & 系统可用内存曲线</h3>
              <p className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                实时采样 · 触及红线自动在安全步骤暂停
              </p>
            </div>
            <span className="font-mono-num text-[11px]" style={{ color: 'var(--warn)' }}>
              上限 {maxImarisRam} GB
            </span>
          </div>

          <svg viewBox="0 0 360 205" className="w-full h-48 overflow-visible">
            <defs>
              <linearGradient id="imarisGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#f59e0b" stopOpacity="0.34" />
                <stop offset="100%" stopColor="#f59e0b" stopOpacity="0.02" />
              </linearGradient>
            </defs>
            {(() => {
              const series = ramSeries.length >= 2 ? ramSeries : [{ label: 'now', imarisGb: imarisRam, availGb: availRam }, { label: 'now', imarisGb: imarisRam, availGb: availRam }]
              const maxScale = Math.max(
                12,
                maxImarisRam * 1.2,
                ...series.map((s) => Math.max(s.imarisGb, s.availGb))
              )
              const limitY = 170 - (Math.min(maxScale, maxImarisRam) / maxScale) * 145
              const ptsImaris = series
                .map((s, i) => {
                  const x = 28 + (i / Math.max(1, series.length - 1)) * 316
                  const y = 170 - (Math.min(maxScale, s.imarisGb) / maxScale) * 145
                  return `${x.toFixed(1)},${y.toFixed(1)}`
                })
                .join(' ')
              const ptsAvail = series
                .map((s, i) => {
                  const x = 28 + (i / Math.max(1, series.length - 1)) * 316
                  const y = 170 - (Math.min(maxScale, s.availGb) / maxScale) * 145
                  return `${x.toFixed(1)},${y.toFixed(1)}`
                })
                .join(' ')
              const areaPath = `M28,170 L${ptsImaris.replace(/ /g, ' L')} L344,170 Z`
              return (
                <>
                  <line x1={28} x2={344} y1={limitY} y2={limitY} stroke="#ef4444" strokeDasharray="4 3" strokeWidth={1.3} />
                  <path d={areaPath} fill="url(#imarisGrad)" />
                  <polyline points={ptsImaris} fill="none" stroke="#f59e0b" strokeWidth={2.2} />
                  <polyline points={ptsAvail} fill="none" stroke="#38bdf8" strokeWidth={1.8} />
                </>
              )
            })()}
            <text x={28} y={194} fontSize={10.5} fill="#f59e0b" className="font-mono-num">
              ■ Imaris RAM ({imarisRam.toFixed(2)}G)
            </text>
            <text x={184} y={194} fontSize={10.5} fill="#38bdf8" className="font-mono-num">
              ■ 系统可用 ({availRam.toFixed(1)}G)
            </text>
          </svg>
        </div>
      </div>

      {/* Bottom: Real HDF5 ROI Results (with Metabase Conditional Heatmap) / Field Queue / Plane Kanban + Preview */}
      <div className="grid grid-cols-1 xl:grid-cols-[1.68fr_1fr] gap-4">
        <div
          className="rounded-xl border overflow-hidden"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div
            className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 border-b"
            style={{ borderColor: 'var(--border-hairline)' }}
          >
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                onClick={() => setTableTab('rois')}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[12px] font-semibold transition-all"
                style={{
                  background: tableTab === 'rois' ? 'var(--accent-soft)' : 'transparent',
                  color: tableTab === 'rois' ? 'var(--accent-text)' : 'var(--text-secondary)',
                }}
              >
                <Table2 className="w-3.5 h-3.5" />
                逐 ROI 热力列表 ({results.length})
              </button>
              <button
                onClick={() => setTableTab('fields')}
                className="px-2.5 py-1 rounded-md text-[12px] font-semibold transition-all"
                style={{
                  background: tableTab === 'fields' ? 'var(--accent-soft)' : 'transparent',
                  color: tableTab === 'fields' ? 'var(--accent-text)' : 'var(--text-secondary)',
                }}
              >
                视野批次列表 ({fieldQueueRows.length})
              </button>
              <button
                onClick={() => setTableTab('kanban')}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-md text-[12px] font-semibold transition-all"
                style={{
                  background: tableTab === 'kanban' ? 'var(--accent-soft)' : 'transparent',
                  color: tableTab === 'kanban' ? 'var(--accent-text)' : 'var(--text-secondary)',
                }}
              >
                <Columns3 className="w-3.5 h-3.5" />
                状态看板视图 (Kanban)
              </button>
            </div>
            <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
              条件热力着色 · 点击行右侧速览
            </span>
          </div>

          <div className="overflow-x-auto max-h-[380px]">
            {tableTab === 'rois' ? (
              (() => {
                const maxTotalVol = Math.max(100, ...results.map((r) => r.total_um3 || 0))
                const maxPctVal = Math.max(10, ...results.filter((r) => r.valid).map((r) => r.percent || 0))
                const maxCiVal = Math.max(
                  0.1,
                  ...results
                    .filter((r) => typeof r.cd68_iba1_ratio === 'number' && Number.isFinite(r.cd68_iba1_ratio))
                    .map((r) => r.cd68_iba1_ratio as number)
                )
                return (
                  <table className="w-full text-left border-collapse text-[12px]">
                    <thead>
                      <tr
                        className="border-b text-[11px] uppercase sticky top-0 z-10"
                        style={{
                          background: 'var(--bg-subtle)',
                          borderColor: 'var(--border-hairline)',
                          color: 'var(--text-muted)',
                        }}
                      >
                        <th className="py-2.5 pl-4 px-3">视野 / ROI</th>
                        <th className="py-2.5 px-3">组别 / 鼠号</th>
                        <th className="py-2.5 px-3 text-right">区室内 µm³</th>
                        <th className="py-2.5 px-3">总量 µm³ (数据条)</th>
                        <th className="py-2.5 px-3">内吞比例 (热力着色)</th>
                        <th className="py-2.5 pr-4 px-3">CD68/IBA1 (热力着色)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {results.map((r, idx) => {
                        const matchedField = fields.find((f) => r.source ? f.path === r.source : f.name === r.image)
                        const volFrac = Math.min(1, Math.max(0.06, (r.total_um3 || 0) / maxTotalVol))
                        const pctFrac = r.valid ? Math.min(1, Math.max(0.06, r.percent / maxPctVal)) : 0
                        const hasCi = typeof r.cd68_iba1_ratio === 'number' && Number.isFinite(r.cd68_iba1_ratio)
                        const ciFrac = hasCi
                          ? Math.min(1, Math.max(0.06, (r.cd68_iba1_ratio as number) / maxCiVal))
                          : 0
                        const emeraldAlpha = (0.08 + pctFrac * 0.24).toFixed(2)
                        const cyanAlpha = (0.08 + ciFrac * 0.24).toFixed(2)

                        return (
                          <tr
                            key={`${r.image}-${r.roi_id}-${idx}`}
                            onClick={() => {
                              if (matchedField) setPreviewFieldId(matchedField.id)
                            }}
                            className="border-b cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                            style={{
                              borderColor: 'var(--border-hairline)',
                              background:
                                matchedField && previewFieldId === matchedField.id
                                  ? 'var(--accent-soft)'
                                  : 'transparent',
                            }}
                          >
                            <td className="py-2 pl-4 px-3 font-mono-num">
                              <div className="font-medium truncate max-w-[190px]" title={r.image}>
                                {r.image}
                              </div>
                              <div className="text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                                {r.roi_id}
                              </div>
                            </td>
                            <td className="py-2 px-3">
                              <span
                                className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium"
                                style={{ background: 'var(--bg-subtle)' }}
                              >
                                <b style={{ color: colorOfGroup(r.group) }}>{r.group}</b> ·{' '}
                                <span className="font-mono-num">{r.mouse_id || '未指定'}</span>
                              </span>
                            </td>
                            <td className="py-2 px-3 text-right font-mono-num">
                              {r.engulfed_um3.toFixed(2)}
                            </td>

                            {/* Superset-style Data Bar for Total Volume */}
                            <td className="py-2 px-3">
                              <div className="relative h-6 rounded overflow-hidden px-2 flex items-center justify-end font-mono-num bg-indigo-500/5 border border-indigo-500/15">
                                <div
                                  className="absolute inset-y-0 left-0 bg-indigo-500/20"
                                  style={{ width: `${(volFrac * 100).toFixed(1)}%` }}
                                />
                                <span className="relative z-10 text-[11.5px] font-medium">
                                  {r.total_um3.toFixed(1)}
                                </span>
                              </div>
                            </td>

                            {/* Metabase-style Conditional Heatmap Cell for Engulfment % */}
                            <td className="py-2 px-3">
                              {r.valid ? (
                                <div
                                  className="relative h-6 rounded overflow-hidden px-2 flex items-center justify-between font-mono-num"
                                  style={{
                                    background: `rgba(16, 185, 129, ${emeraldAlpha})`,
                                    border: `1px solid rgba(16, 185, 129, ${Math.min(
                                      0.55,
                                      pctFrac * 0.6
                                    ).toFixed(2)})`,
                                  }}
                                >
                                  <div
                                    className="absolute bottom-0 left-0 h-1 bg-emerald-500"
                                    style={{ width: `${(pctFrac * 100).toFixed(1)}%` }}
                                  />
                                  <span className="relative z-10 font-bold text-emerald-600 dark:text-emerald-300">
                                    {r.percent.toFixed(2)}%
                                  </span>
                                </div>
                              ) : (
                                <span style={{ color: 'var(--warn)' }}>无效(0)</span>
                              )}
                            </td>

                            {/* Metabase-style Conditional Heatmap Cell for CD68/IBA1 */}
                            <td className="py-2 pr-4 px-3">
                              {hasCi ? (
                                <div
                                  className="relative h-6 rounded overflow-hidden px-2 flex items-center justify-end font-mono-num"
                                  style={{
                                    background: `rgba(14, 165, 233, ${cyanAlpha})`,
                                    border: `1px solid rgba(14, 165, 233, ${Math.min(
                                      0.55,
                                      ciFrac * 0.6
                                    ).toFixed(2)})`,
                                  }}
                                >
                                  <div
                                    className="absolute bottom-0 left-0 h-1 bg-sky-500"
                                    style={{ width: `${(ciFrac * 100).toFixed(1)}%` }}
                                  />
                                  <span className="relative z-10 font-bold text-sky-700 dark:text-sky-300">
                                    {(r.cd68_iba1_ratio as number).toFixed(4)}
                                  </span>
                                </div>
                              ) : (
                                <span className="font-mono-num" style={{ color: 'var(--text-muted)' }}>
                                  —
                                </span>
                              )}
                            </td>
                          </tr>
                        )
                      })}
                      {results.length === 0 && (
                        <tr>
                          <td
                            colSpan={6}
                            className="py-10 text-center text-[12px]"
                            style={{ color: 'var(--text-muted)' }}
                          >
                            当前尚无已完成统计的 ROI 核验记录（可切换至「状态看板视图」查看待运行视野）
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                )
              })()
            ) : tableTab === 'fields' ? (
              <table className="w-full text-left border-collapse text-[12px]">
                <thead>
                  <tr
                    className="border-b text-[11px] uppercase sticky top-0"
                    style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}
                  >
                    <th className="py-2.5 pl-4 px-3">视野</th>
                    <th className="py-2.5 px-3">样本</th>
                    <th className="py-2.5 px-3 text-right">ROI</th>
                    <th className="py-2.5 pr-4 px-3 text-right">核验状态</th>
                  </tr>
                </thead>
                <tbody>
                  {fieldQueueRows.map((f, idx) => (
                    <tr
                      key={f.source || f.id || idx}
                      className="border-b"
                      style={{ borderColor: 'var(--border-hairline)' }}
                    >
                      <td className="py-2 pl-4 px-3 font-mono-num">
                        <div className="font-medium truncate max-w-[210px]">{f.image || f.name}</div>
                        {f.error && (
                          <div className="text-[10.5px]" style={{ color: 'var(--danger)' }}>
                            {f.error}
                          </div>
                        )}
                      </td>
                      <td className="py-2 px-3 text-[11.5px]">
                        {[f.group, f.mouse_id, f.section_id && `片${f.section_id}`].filter(Boolean).join(' · ') || '—'}
                      </td>
                      <td className="py-2 px-3 text-right font-mono-num">
                        {f.roi_count ?? '—'}
                        {f.reused ? ' (复用)' : ''}
                      </td>
                      <td className="py-2 pr-4 px-3 text-right">
                        {(() => {
                          const sm = statusVisual(f.status)
                          return (
                            <span
                              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium"
                              style={{ background: sm.badgeBg, color: sm.badgeText }}
                            >
                              <span aria-hidden="true" className="font-bold">
                                {sm.glyph}
                              </span>
                              {BATCH_STATUS_NAMES[f.status] || sm.label}
                            </span>
                          )
                        })()}
                      </td>
                    </tr>
                  ))}
                  {fieldQueueRows.length === 0 && (
                    <tr>
                      <td colSpan={4} className="py-10 text-center text-[12px]" style={{ color: 'var(--text-muted)' }}>
                        尚无视野批次队列
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            ) : (
              /* Plane-inspired 3-Column Status Kanban View: 待运行 · 建面中 · 已核验 */
              (() => {
                const runningStates = new Set(['running', 'retrying', 'preparing', 'releasing', 'verifying', 'exporting'])
                const rows =
                  fieldQueueRows.length > 0
                    ? fieldQueueRows
                    : fields
                        .filter((f) => f.rois.length > 0)
                        .map((f) => ({
                          id: f.id,
                          name: f.name,
                          image: f.name,
                          source: f.path,
                          group: f.sample.group,
                          mouse_id: f.sample.mouse_id,
                          section_id: f.sample.section_id,
                          roi_count: f.rois.filter((r) => r.decision === 'keep').length || f.rois.length,
                          status: 'queued',
                        }))

                const queuedCols = rows.filter(
                  (r) => !runningStates.has(r.status) && r.status !== 'complete'
                )
                const runningCols = rows.filter((r) => runningStates.has(r.status))
                const doneCols = rows.filter((r) => r.status === 'complete')

                return (
                  <div className="p-3.5 grid grid-cols-1 md:grid-cols-3 gap-3 bg-[var(--bg-subtle)]/50">
                    {/* Column 1: 待运行 */}
                    <div
                      className="rounded-xl border p-2.5 space-y-2"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    >
                      <div className="flex items-center justify-between px-1">
                        <span className="flex items-center gap-1.5 text-[12px] font-semibold">
                          <span className="w-2 h-2 rounded-full border-2 border-indigo-400 inline-block" />
                          待运行 · 排队中
                        </span>
                        <span className="px-1.5 py-0.2 rounded-full text-[10.5px] font-mono-num bg-slate-500/15">
                          {queuedCols.length}
                        </span>
                      </div>
                      <div className="space-y-2 max-h-[290px] overflow-y-auto pr-0.5">
                        {queuedCols.map((item, i) => {
                          const sm = statusVisual(item.status)
                          const isErr = item.status === 'failed' || item.status === 'needs_repair'
                          const isWarn = item.status === 'stopped'
                          return (
                            <div
                              key={item.source || item.id || i}
                              onClick={() => {
                                const mf = fields.find((f) => f.path === item.source || f.name === item.image)
                                if (mf) setPreviewFieldId(mf.id)
                              }}
                              className="p-2.5 rounded-lg border cursor-pointer transition-transform hover:-translate-y-0.5"
                              style={{
                                background: 'var(--bg-surface)',
                                borderColor: isErr
                                  ? 'rgba(239,68,68,0.55)'
                                  : isWarn
                                  ? 'rgba(245,158,11,0.5)'
                                  : 'var(--border-hairline)',
                              }}
                            >
                              <div className="flex items-center justify-between gap-1">
                                <span className="font-mono-num text-[11.5px] font-semibold truncate">
                                  {item.image || item.name}
                                </span>
                                <span className="px-1.5 py-0.2 rounded text-[10px] font-mono-num bg-indigo-500/15 text-indigo-400">
                                  {item.roi_count ?? 1} ROI
                                </span>
                              </div>
                              <div className="mt-1.5 flex items-center justify-between text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                                <span>{[item.group, item.mouse_id].filter(Boolean).join(' · ') || '待核对'}</span>
                                <span className="inline-flex items-center gap-1 font-medium" style={{ color: sm.badgeText }}>
                                  <span aria-hidden="true">{sm.glyph}</span>
                                  {BATCH_STATUS_NAMES[item.status] || sm.label}
                                </span>
                              </div>
                            </div>
                          )
                        })}
                        {queuedCols.length === 0 && (
                          <div className="py-6 text-center text-[11px] border border-dashed rounded-lg" style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}>
                            无待运行视野
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Column 2: 建面中 */}
                    <div
                      className="rounded-xl border p-2.5 space-y-2"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    >
                      <div className="flex items-center justify-between px-1">
                        <span className="flex items-center gap-1.5 text-[12px] font-semibold">
                          <span className="w-2 h-2 rounded-full bg-amber-400 animate-ping inline-block" />
                          建面中 · ImarisXT
                        </span>
                        <span className="px-1.5 py-0.2 rounded-full text-[10.5px] font-mono-num bg-amber-500/15 text-amber-500">
                          {runningCols.length}
                        </span>
                      </div>
                      <div className="space-y-2 max-h-[290px] overflow-y-auto pr-0.5">
                        {runningCols.map((item, i) => (
                          <div
                            key={item.source || item.id || i}
                            className="p-2.5 rounded-lg border"
                            style={{ background: 'var(--bg-surface)', borderColor: 'rgba(245,158,11,0.5)' }}
                          >
                            <div className="font-mono-num text-[11.5px] font-semibold truncate">
                              {item.image || item.name}
                            </div>
                            <div className="mt-1.5 h-1.5 rounded-full bg-amber-500/15 overflow-hidden">
                              <div className="h-full w-2/3 bg-amber-500 rounded-full animate-pulse" />
                            </div>
                            <div className="mt-1.5 flex items-center justify-between text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                              <span>{BATCH_STATUS_NAMES[item.status] || item.status}</span>
                              <span>
                                {method.roles.cell.protein}→{method.roles.compartment.protein}→{method.roles.target.protein}
                              </span>
                            </div>
                          </div>
                        ))}
                        {runningCols.length === 0 && (
                          <div className="py-6 text-center text-[11px] border border-dashed rounded-lg" style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}>
                            当前无正在建面的视野
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Column 3: 已核验 */}
                    <div
                      className="rounded-xl border p-2.5 space-y-2"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    >
                      <div className="flex items-center justify-between px-1">
                        <span className="flex items-center gap-1.5 text-[12px] font-semibold">
                          <span className="w-2 h-2 rounded-full bg-emerald-500 inline-block" />
                          已核验 · 原子交付
                        </span>
                        <span className="px-1.5 py-0.2 rounded-full text-[10.5px] font-mono-num bg-emerald-500/15 text-emerald-500">
                          {doneCols.length}
                        </span>
                      </div>
                      <div className="space-y-2 max-h-[290px] overflow-y-auto pr-0.5">
                        {doneCols.map((item, i) => {
                          const fieldRois = results.filter(
                            (r) => r.image === (item.image || item.name) && r.valid
                          )
                          const meanP = fieldRois.length
                            ? fieldRois.reduce((a, b) => a + b.percent, 0) / fieldRois.length
                            : null
                          return (
                            <div
                              key={item.source || item.id || i}
                              onClick={() => {
                                const mf = fields.find(
                                  (f) => f.path === item.source || f.name === (item.image || item.name)
                                )
                                if (mf) setPreviewFieldId(mf.id)
                              }}
                              className="p-2.5 rounded-lg border cursor-pointer transition-transform hover:-translate-y-0.5"
                              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                            >
                              <div className="flex items-center justify-between gap-1">
                                <span className="font-mono-num text-[11.5px] font-semibold truncate">
                                  {item.image || item.name}
                                </span>
                                {meanP !== null && (
                                  <span className="px-1.5 py-0.2 rounded text-[10px] font-mono-num font-bold bg-emerald-500/15 text-emerald-500">
                                    {meanP.toFixed(1)}%
                                  </span>
                                )}
                              </div>
                              <div className="mt-1.5 flex items-center justify-between text-[10.5px]" style={{ color: 'var(--text-muted)' }}>
                                <span>{[item.group, item.mouse_id].filter(Boolean).join(' · ') || '—'}</span>
                                <span className="inline-flex items-center gap-1 text-emerald-500 font-mono-num">
                                  <ShieldCheck className="w-3 h-3" />
                                  HDF5+IMS
                                </span>
                              </div>
                            </div>
                          )
                        })}
                        {doneCols.length === 0 && (
                          <div className="py-6 text-center text-[11px] border border-dashed rounded-lg" style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}>
                            尚无已核验交付视野
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                )
              })()
            )}
          </div>
        </div>

        {/* Right: Quick Preview & Real Atomic Delivery Controls */}
        <div className="space-y-4">
          {previewField && (
            <div
              className="p-4 rounded-xl border space-y-2.5"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold truncate">{previewField.name}</span>
                <button
                  onClick={() => onJumpToField(previewField.id)}
                  className="flex items-center gap-1 text-[11.5px] font-medium shrink-0"
                  style={{ color: 'var(--accent-text)' }}
                >
                  全屏选区
                  <ExternalLink className="w-3 h-3" />
                </button>
              </div>
              <div className="relative h-36 rounded-lg overflow-hidden bg-[#05070b] border border-white/10 flex items-center justify-center">
                <div
                  className="relative h-full max-w-full"
                  style={{ aspectRatio: `${previewField.size_xyz[0]} / ${previewField.size_xyz[1]}` }}
                >
                  {previewField.preview_ready && (
                    <img
                      src={`/previews/${encodeURIComponent(previewField.id)}/c${method.roles.target.channel}_mip.png${
                        previewVersion ? `?v=${previewVersion}` : ''
                      }`}
                      alt={previewField.name}
                      className="w-full h-full block opacity-70"
                    />
                  )}
                  {previewField.rois.map((r, i) => (
                    <div
                      key={r.id}
                      style={{
                        position: 'absolute',
                        left: `${((r.roi[0] - 1) / previewField.size_xyz[0]) * 100}%`,
                        top: `${((r.roi[2] - 1) / previewField.size_xyz[1]) * 100}%`,
                        width: `${((r.roi[1] - r.roi[0] + 1) / previewField.size_xyz[0]) * 100}%`,
                        height: `${((r.roi[3] - r.roi[2] + 1) / previewField.size_xyz[1]) * 100}%`,
                        border: `1.5px solid ${i === 0 ? '#facc15' : '#34d399'}`,
                      }}
                    />
                  ))}
                </div>
                <span className="absolute bottom-2 left-2 px-2 py-0.5 rounded bg-black/75 text-[10.5px] font-mono-num text-slate-300">
                  {previewField.sample.group || '未分组'} · {previewField.sample.mouse_id || '—'} · {previewField.rois.length} ROI
                </span>
              </div>
            </div>
          )}

          <div
            className="p-4 rounded-xl border space-y-2"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
          >
            <div className="text-[13px] font-semibold">成果原子交付</div>
            <button
              disabled={!canExportExcel}
              onClick={() => onExportExcel(verifyReq?.runId).catch(onError)}
              className="w-full px-3 py-2 rounded-lg border text-left flex items-center gap-2.5 text-[12.5px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-45"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              <FileSpreadsheet className="w-4 h-4 text-emerald-500" />
              <span>导出总工作簿 (.xlsx)</span>
            </button>
            <button
              disabled={!canExportExcel || fileReporting}
              title={fileReporting ? '批次含小鼠编号未指定的文件，可导出总工作簿' : undefined}
              onClick={() => onExportExcelByMouse(verifyReq?.runId).catch(onError)}
              className="w-full px-3 py-2 rounded-lg border text-left flex items-center gap-2.5 text-[12.5px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-45"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              <BookOpen className="w-4 h-4 text-indigo-500" />
              <span>导出按鼠独立分册</span>
            </button>
            <button
              disabled={!canOpenOutput}
              onClick={() => onOpenAnalysisOutput(verifyReq?.runId).catch(onError)}
              className="w-full px-3 py-2 rounded-lg border text-left flex items-center gap-2.5 text-[12.5px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-45"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              <FolderOutput className="w-4 h-4 text-amber-500" />
              <span>打开成果与独立 .ims 目录</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
