import React, { useEffect, useRef, useState } from 'react'
import {
  X,
  Crosshair,
  RefreshCw,
  Maximize2,
  Minimize2,
  CheckCircle2,
  Loader2,
  AlertCircle,
} from 'lucide-react'
import { api } from '../api/client'

interface CalibrationModalProps {
  open: boolean
  onClose: () => void
  onComplete: () => Promise<void>
  onToast: (msg: string) => void
}

type CalStep = 'preparing' | 'pick_edit' | 'loading_unify' | 'pick_unify' | 'verifying' | 'done' | 'error'

export const CalibrationModal: React.FC<CalibrationModalProps> = ({
  open,
  onClose,
  onComplete,
  onToast,
}) => {
  const [step, setStep] = useState<CalStep>('preparing')
  const [panelZoom, setPanelZoom] = useState(true)
  const [imgs, setImgs] = useState<{ panel: string; full: string }>({ panel: '', full: '' })
  const [meta, setMeta] = useState<{ clientSize: [number, number]; dpi: number; version: string } | null>(null)
  const [hoverPt, setHoverPt] = useState<{ x: number; y: number } | null>(null)
  const [editPt, setEditPt] = useState<[number, number] | null>(null)
  const [unifyPt, setUnifyPt] = useState<[number, number] | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const imgRef = useRef<HTMLImageElement>(null)
  const abortRef = useRef<AbortController | null>(null)

  const startWizard = async () => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    const signal = ctrl.signal
    setStep('preparing')
    setPanelZoom(true)
    setImgs({ panel: '', full: '' })
    setEditPt(null)
    setUnifyPt(null)
    setErrorMsg(null)
    try {
      const r = await api.calibrateStart({ signal })
      if (signal.aborted) return
      setImgs({ panel: r.panel_url || r.image_url, full: r.image_url || r.panel_url })
      setMeta({ clientSize: r.client_size, dpi: r.dpi, version: r.version || 'Imaris 10.1' })
      setStep('pick_edit')
    } catch (err: unknown) {
      if (signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return
      setErrorMsg(err instanceof Error ? err.message : String(err))
      setStep('error')
    }
  }

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort()
      return
    }
    const ctrl = new AbortController()
    abortRef.current = ctrl
    ;(async () => {
      setStep('preparing')
      setPanelZoom(true)
      setImgs({ panel: '', full: '' })
      setEditPt(null)
      setUnifyPt(null)
      setErrorMsg(null)
      try {
        const r = await api.calibrateStart({ signal: ctrl.signal })
        if (ctrl.signal.aborted) return
        setImgs({ panel: r.panel_url || r.image_url, full: r.image_url || r.panel_url })
        setMeta({ clientSize: r.client_size, dpi: r.dpi, version: r.version || 'Imaris 10.1' })
        setStep('pick_edit')
      } catch (err: unknown) {
        if (ctrl.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return
        setErrorMsg(err instanceof Error ? err.message : String(err))
        setStep('error')
      }
    })()
    return () => {
      ctrl.abort()
      abortRef.current?.abort()
    }
  }, [open])

  const isBusy = step === 'preparing' || step === 'loading_unify' || step === 'verifying'

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isBusy) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, isBusy, onClose])

  if (!open) return null

  const currentSrc = panelZoom ? imgs.panel || imgs.full : imgs.full || imgs.panel

  const computeNaturalCoords = (e: React.MouseEvent<HTMLImageElement>): [number, number] | null => {
    const img = imgRef.current
    if (!img || !img.naturalWidth || !img.naturalHeight) return null
    const rect = img.getBoundingClientRect()
    if (!rect.width || !rect.height) return null
    const x = Math.round(((e.clientX - rect.left) / rect.width) * img.naturalWidth)
    const y = Math.round(((e.clientY - rect.top) / rect.height) * img.naturalHeight)
    return [x, y]
  }

  const handleImageClick = async (e: React.MouseEvent<HTMLImageElement>) => {
    if (step !== 'pick_edit' && step !== 'pick_unify') return
    const pt = computeNaturalCoords(e)
    if (!pt) return
    const [x, y] = pt
    setErrorMsg(null)
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl

    try {
      if (step === 'pick_edit') {
        setStep('loading_unify')
        const r = await api.calibrateEdit(x, y, ctrl.signal)
        if (ctrl.signal.aborted) return
        setEditPt(r.edit || [x, y])
        setImgs({ panel: r.panel_url || r.image_url, full: r.image_url || r.panel_url })
        setStep('pick_unify')
      } else if (step === 'pick_unify') {
        setUnifyPt([x, y])
        setStep('verifying')
        await api.calibrateUnify(x, y, { signal: ctrl.signal })
        if (ctrl.signal.aborted) return
        setStep('done')
        await onComplete()
        onToast('Imaris Edit / Unify 校准通过：API 已确认 2 碎片 → 1 统一对象 ✓')
      }
    } catch (err: unknown) {
      if (ctrl.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return
      setErrorMsg(err instanceof Error ? err.message : String(err))
      setStep(step === 'pick_unify' ? 'pick_unify' : 'pick_edit')
    }
  }

  const handleMouseMove = (e: React.MouseEvent<HTMLImageElement>) => {
    const pt = computeNaturalCoords(e)
    if (pt) setHoverPt({ x: pt[0], y: pt[1] })
  }

  const stepIndex =
    step === 'preparing' || step === 'error'
      ? 0
      : step === 'pick_edit' || step === 'loading_unify'
      ? 1
      : step === 'pick_unify' || step === 'verifying'
      ? 2
      : 3

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="校准 Imaris 10.1 Edit / Unify 按钮位置"
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'rgba(6, 9, 15, 0.62)', backdropFilter: 'blur(5px)' }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !isBusy) onClose()
      }}
    >
      <div
        className="w-full max-w-[940px] rounded-2xl border overflow-hidden flex flex-col max-h-[92vh]"
        style={{
          background: 'var(--bg-surface)',
          borderColor: 'var(--border-strong)',
          boxShadow: 'var(--shadow-float)',
        }}
      >
        {/* Modal Header */}
        <div
          className="px-5 py-3.5 flex items-center justify-between border-b"
          style={{ borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-center gap-2.5">
            <div
              className="w-8 h-8 rounded-lg flex items-center justify-center"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
            >
              <Crosshair className="w-4 h-4" />
            </div>
            <div>
              <div className="text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
                免联网 / 免 AI 本地按钮定位 · 换电脑 / 换分辨率必做
              </div>
              <h3 className="text-[15px] font-semibold">校准 Imaris 10.1 Edit / Unify 按钮位置</h3>
            </div>
          </div>
          <button
            disabled={isBusy}
            onClick={onClose}
            aria-label="关闭校准向导"
            title="关闭校准向导 (Esc)"
            className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] disabled:opacity-40"
            style={{ color: 'var(--text-muted)' }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* 3-Step Progress Strip */}
        <div
          className="px-5 py-2.5 border-b grid grid-cols-3 gap-3 text-[12px]"
          style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
        >
          {[
            { idx: 1, title: '① 点选 Edit 铅笔图标', sub: editPt ? `已记 (${editPt[0]}, ${editPt[1]})` : '打开 Surface 编辑页' },
            { idx: 2, title: '② 点选 Unify 按钮', sub: unifyPt ? `已记 (${unifyPt[0]}, ${unifyPt[1]})` : '定位原生合并按钮' },
            { idx: 3, title: '③ 2→1 实测验证', sub: step === 'done' ? 'API 确认合并为 1 对象' : '自动校验非纯色与合并' },
          ].map((s) => {
            const done = stepIndex > s.idx || (stepIndex === 3 && s.idx === 3)
            const current = stepIndex === s.idx && step !== 'done'
            return (
              <div
                key={s.idx}
                className="px-3 py-1.5 rounded-lg border flex items-center gap-2.5"
                style={{
                  background: done ? 'var(--ok-soft)' : current ? 'var(--accent-soft)' : 'var(--bg-surface)',
                  borderColor: done
                    ? 'rgba(16,185,129,0.35)'
                    : current
                    ? 'rgba(99,102,241,0.45)'
                    : 'var(--border-hairline)',
                }}
              >
                {done ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" />
                ) : (
                  <span
                    className="w-5 h-5 rounded-full text-[11px] font-mono-num font-bold flex items-center justify-center shrink-0"
                    style={{
                      background: current ? 'var(--accent)' : 'var(--bg-subtle)',
                      color: current ? '#fff' : 'var(--text-muted)',
                    }}
                  >
                    {s.idx}
                  </span>
                )}
                <div className="min-w-0">
                  <div className="font-semibold truncate">{s.title}</div>
                  <div className="text-[10.5px] font-mono-num truncate" style={{ color: 'var(--text-muted)' }}>
                    {s.sub}
                  </div>
                </div>
              </div>
            )
          })}
        </div>

        {/* Instruction Banner */}
        <div className="px-5 pt-3.5">
          <div
            className="px-3.5 py-2.5 rounded-xl border flex items-center justify-between gap-3 text-[12.5px]"
            style={{
              background:
                step === 'done' ? 'var(--ok-soft)' : errorMsg ? 'var(--danger-soft)' : 'var(--warn-soft)',
              borderColor:
                step === 'done'
                  ? 'rgba(16,185,129,0.3)'
                  : errorMsg
                  ? 'rgba(239,68,68,0.3)'
                  : 'rgba(245,158,11,0.3)',
              color: step === 'done' ? 'var(--ok)' : errorMsg ? 'var(--danger)' : 'var(--warn)',
            }}
          >
            <span className="flex items-center gap-2 font-medium whitespace-pre-wrap">
              {isBusy && <Loader2 className="w-4 h-4 animate-spin shrink-0" />}
              {step === 'done' && <CheckCircle2 className="w-4 h-4 shrink-0" />}
              {errorMsg && !isBusy && <AlertCircle className="w-4 h-4 shrink-0" />}
              <span>
                {errorMsg
                  ? errorMsg
                  : step === 'preparing'
                  ? '正在启动 Imaris 10.1 并生成双碎片测试 Surface 场景，请稍候…'
                  : step === 'pick_edit'
                  ? '第 1 / 2 步：请直接在下方 Imaris 截图中点击左侧 Surface 面板的 Edit（铅笔图标）中心位置'
                  : step === 'loading_unify'
                  ? '已记录 Edit 坐标，正在点击展开 Edit 面板并重新截图…'
                  : step === 'pick_unify'
                  ? '第 2 / 2 步：请在展开的 Edit 面板中直接点击 Unify 合并按钮中心位置'
                  : step === 'verifying'
                  ? '正在调用 ImarisXT 实测点击 Edit → Unify，核验 2 个碎片是否成功合并为 1 个对象…'
                  : '✓ 校准通过！ImarisXT API 已确认 2 碎片 → 1 统一对象，按钮坐标已绑定本机分辨率与 DPI。'}
              </span>
            </span>
          </div>
        </div>

        {/* Real Imaris Capture Image Stage */}
        <div className="p-5 flex-1 min-h-0 flex flex-col">
          <div
            className="relative flex-1 min-h-[340px] max-h-[56vh] rounded-xl overflow-auto border flex items-center justify-center bg-[#0d1016]"
            style={{ borderColor: 'var(--border-strong)' }}
          >
            {currentSrc ? (
              <img
                ref={imgRef}
                src={currentSrc}
                alt="Imaris 校准截图"
                onClick={handleImageClick}
                onMouseMove={handleMouseMove}
                onMouseLeave={() => setHoverPt(null)}
                className="max-w-full max-h-full object-contain select-none"
                style={{ cursor: step === 'pick_edit' || step === 'pick_unify' ? 'crosshair' : 'default' }}
              />
            ) : (
              <div className="text-[12.5px] text-slate-400 p-8 text-center">
                {step === 'error' ? '未能捕获 Imaris 窗口画面，请确认 Imaris 10.1 已正确安装后点击“重新截图”。' : '等待 Imaris 截图…'}
              </div>
            )}

            {isBusy && (
              <div className="absolute inset-0 bg-black/50 backdrop-blur-[2px] flex flex-col items-center justify-center gap-2 text-white">
                <Loader2 className="w-7 h-7 animate-spin text-indigo-400" />
                <span className="text-[12.5px] font-medium">
                  {step === 'preparing'
                    ? '正在启动 Imaris 并捕获窗口画面…'
                    : step === 'loading_unify'
                    ? '正在点击 Edit 并重新捕获…'
                    : '正在执行 ImarisXT 2→1 实测…'}
                </span>
              </div>
            )}

            {hoverPt && (step === 'pick_edit' || step === 'pick_unify') && (
              <div className="pointer-events-none absolute bottom-2.5 right-2.5 px-2 py-0.5 rounded bg-black/80 border border-white/15 text-[10.5px] font-mono-num text-sky-300">
                点击坐标 ({hoverPt.x}, {hoverPt.y})
              </div>
            )}
          </div>

          {/* Footer Controls */}
          <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <div className="font-mono-num" style={{ color: 'var(--text-muted)' }}>
              {meta
                ? `窗口 ${meta.clientSize[0]}×${meta.clientSize[1]} · ${meta.dpi} DPI · ${meta.version}`
                : '等待读取本机 Imaris 窗口尺寸与 DPI…'}
            </div>
            <div className="flex items-center gap-2">
              <button
                disabled={!imgs.panel && !imgs.full}
                onClick={() => setPanelZoom((z) => !z)}
                className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border hover:bg-[var(--bg-hover)] disabled:opacity-40"
                style={{ borderColor: 'var(--border-hairline)' }}
              >
                {panelZoom ? <Minimize2 className="w-3.5 h-3.5" /> : <Maximize2 className="w-3.5 h-3.5" />}
                {panelZoom ? '切换完整窗口' : '切换左侧放大面板'}
              </button>
              <button
                disabled={isBusy}
                onClick={startWizard}
                className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border hover:bg-[var(--bg-hover)] disabled:opacity-40"
                style={{ borderColor: 'var(--border-hairline)' }}
              >
                <RefreshCw className="w-3.5 h-3.5" />
                重新截图
              </button>
              {step === 'done' && (
                <button
                  onClick={onClose}
                  className="px-4 h-8 rounded-lg text-white font-medium"
                  style={{ background: 'var(--ok)' }}
                >
                  完成并关闭
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
