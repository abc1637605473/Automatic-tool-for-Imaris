import React, { useEffect, useRef, useState } from 'react'
import {
  X,
  ShieldCheck,
  FileCheck,
  Keyboard,
  Check,
  Trash2,
  AlertTriangle,
  RotateCcw,
  HardDrive,
  FolderX,
  Eraser,
  Tags,
  Upload,
  FolderOutput,
  Snowflake,
  Loader2,
} from 'lucide-react'
import type {
  BackendResourcePolicy,
  BackendResourceSample,
  BackendResourcesResponse,
  DrawerType,
  ResetOptions,
} from '../types'

interface SlideDrawerProps {
  drawer: DrawerType
  onClose: () => void
  resourcesData: BackendResourcesResponse | null
  onSaveResources: (next: BackendResourcePolicy) => Promise<void>
  statsForReset: {
    dirCount: number
    fieldCount: number
    roiCount: number
    cacheGb: number
    groupCount: number
  }
  canUndoReset: boolean
  onExecuteReset: (opts: ResetOptions) => Promise<void>
  onUndoReset: () => Promise<void>
  onExportReview: () => Promise<string>
  onImportReview: (obj: unknown) => Promise<void>
  onImportLegacyDirectory: () => Promise<string>
  onFreezeSelection: () => Promise<string>
  onOpenExportDir: () => Promise<void>
  onToast: (msg: string) => void
  onError: (err: unknown) => void
}

const DEFAULT_POLICY: BackendResourcePolicy = {
  min_system_free_gb: 3,
  min_output_free_gb: 5,
  min_available_ram_gb: 1,
  max_cache_gb: 20,
  max_imaris_ram_gb: 10,
  cleanup_intermediates: true,
}

const fmt = (n?: number) => (typeof n === 'number' && Number.isFinite(n) ? n.toFixed(2) : '—')

export const SlideDrawer: React.FC<SlideDrawerProps> = ({
  drawer,
  onClose,
  resourcesData,
  onSaveResources,
  statsForReset,
  canUndoReset,
  onExecuteReset,
  onUndoReset,
  onExportReview,
  onImportReview,
  onImportLegacyDirectory,
  onFreezeSelection,
  onOpenExportDir,
  onToast,
  onError,
}) => {
  const [limits, setLimits] = useState<BackendResourcePolicy>(resourcesData?.policy || DEFAULT_POLICY)
  const [resetOpts, setResetOpts] = useState<ResetOptions>({
    clearDirectoriesAndFields: true,
    clearRoisOnly: true,
    clearInternalCache: true,
    resetGroupsAndRules: false,
  })
  const [confirmArm, setConfirmArm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [exportOutput, setExportOutput] = useState<string>('')
  const importInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (resourcesData?.policy) {
      setLimits(resourcesData.policy)
    }
  }, [resourcesData?.policy, drawer])

  useEffect(() => {
    setConfirmArm(false)
    setExportOutput('')
  }, [drawer])

  useEffect(() => {
    if (!drawer) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) {
        setConfirmArm(false)
        onClose()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [drawer, busy, onClose])

  if (!drawer) return null

  const titles: Record<
    Exclude<DrawerType, null>,
    { eyebrow: string; title: string; icon: React.ReactNode; danger?: boolean }
  > = {
    resources: { eyebrow: '系统保护', title: '资源与缓存安全限额', icon: <ShieldCheck className="w-4 h-4" /> },
    export: { eyebrow: '选区交接', title: '保存、导入与冻结快照', icon: <FileCheck className="w-4 h-4" /> },
    shortcuts: { eyebrow: '键盘操控', title: '工作台快捷键一览', icon: <Keyboard className="w-4 h-4" /> },
    reset: {
      eyebrow: '工具内部维护',
      title: '清空目录记录、内部缓存与选区',
      icon: <Trash2 className="w-4 h-4" />,
      danger: true,
    },
  }

  const meta = titles[drawer]
  const anyResetSelected =
    resetOpts.clearDirectoriesAndFields ||
    resetOpts.clearRoisOnly ||
    resetOpts.clearInternalCache ||
    resetOpts.resetGroupsAndRules

  const sample: BackendResourceSample | undefined = resourcesData?.sample

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={meta.title}
      className="fixed inset-0 z-40 flex justify-end"
      style={{ background: 'rgba(6, 9, 15, 0.36)', backdropFilter: 'blur(3px)' }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) {
          setConfirmArm(false)
          onClose()
        }
      }}
    >
      <div
        className="w-full max-w-[476px] h-full flex flex-col border-l overflow-hidden"
        style={{
          background: 'var(--bg-surface)',
          borderColor: 'var(--border-strong)',
          boxShadow: 'var(--shadow-float)',
        }}
      >
        <div
          className="px-5 py-4 flex items-center justify-between border-b"
          style={{ borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-center gap-2.5">
            <div
              className="w-8 h-8 rounded-lg flex items-center justify-center"
              style={{
                background: meta.danger ? 'var(--danger-soft)' : 'var(--accent-soft)',
                color: meta.danger ? 'var(--danger)' : 'var(--accent-text)',
              }}
            >
              {meta.icon}
            </div>
            <div>
              <div className="text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
                {meta.eyebrow}
              </div>
              <h3 className="text-[15px] font-semibold">{meta.title}</h3>
            </div>
          </div>
          <button
            disabled={busy}
            onClick={() => {
              setConfirmArm(false)
              onClose()
            }}
            aria-label="关闭侧边抽屉"
            title="关闭 (Esc)"
            className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-muted)' }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-4 text-[12.5px]">
          {/* ================= Reset / Clear Records & Cache ================= */}
          {drawer === 'reset' && (
            <div className="space-y-4">
              <div
                className="p-3.5 rounded-xl border space-y-1"
                style={{ background: 'var(--ok-soft)', borderColor: 'rgba(16,185,129,0.28)', color: 'var(--ok)' }}
              >
                <div className="flex items-center gap-1.5 font-semibold text-[12.5px]">
                  <ShieldCheck className="w-4 h-4 shrink-0" />
                  原始图像与最终统计成果 100% 安全
                </div>
                <p className="text-[11.5px] leading-relaxed opacity-90">
                  此操作仅清理工具自身内部的登记目录、预览缓存与选区草稿，<b>绝不删除</b>硬盘上的原始 OIB/ND2/IMS 图像，也<b>绝不删除</b>已导出的 Excel、历史运行记录与最终 .ims 成果。
                </p>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    setConfirmArm(false)
                    setResetOpts({
                      clearDirectoriesAndFields: false,
                      clearRoisOnly: false,
                      clearInternalCache: true,
                      resetGroupsAndRules: false,
                    })
                  }}
                  className="flex-1 h-8 rounded-lg border text-[11.5px] font-medium hover:bg-[var(--bg-hover)]"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                >
                  仅清内部缓存 ({statsForReset.cacheGb.toFixed(2)} GB)
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setConfirmArm(false)
                    setResetOpts({
                      clearDirectoriesAndFields: true,
                      clearRoisOnly: true,
                      clearInternalCache: true,
                      resetGroupsAndRules: false,
                    })
                  }}
                  className="flex-1 h-8 rounded-lg border text-[11.5px] font-medium hover:bg-[var(--bg-hover)]"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                >
                  新实验 / 换电脑清空
                </button>
              </div>

              <div className="space-y-2">
                {[
                  {
                    key: 'clearDirectoriesAndFields' as const,
                    icon: <FolderX className="w-4 h-4 text-rose-500" />,
                    title: '清空已登记数据目录与视野列表',
                    desc: '移除所有目录路径记录与视野列表（同时清空这些视野下的选区）',
                    badge: `${statsForReset.dirCount} 目录 · ${statsForReset.fieldCount} 视野`,
                  },
                  {
                    key: 'clearRoisOnly' as const,
                    icon: <Eraser className="w-4 h-4 text-amber-500" />,
                    title: '清空全部画布选区（ROI 坐标与备注）',
                    desc: '保留视野列表和目录，仅清除所有已画 ROI 框并将视野重置为“待框选”',
                    badge: `${statsForReset.roiCount} 个 ROI`,
                  },
                  {
                    key: 'clearInternalCache' as const,
                    icon: <HardDrive className="w-4 h-4 text-sky-500" />,
                    title: '清理工具内部缓存与浏览预览图',
                    desc: '清理 previews、converted_sources 与内部临时缓存（可随时按需再生）',
                    badge: `${statsForReset.cacheGb.toFixed(2)} GB`,
                  },
                  {
                    key: 'resetGroupsAndRules' as const,
                    icon: <Tags className="w-4 h-4 text-indigo-500" />,
                    title: '重置实验组清单与命名规则',
                    desc: '将实验组与命名规则恢复为默认配置（默认不勾选）',
                    badge: `${statsForReset.groupCount} 组`,
                  },
                ].map((item) => {
                  const checked = resetOpts[item.key]
                  const disabledByDir = item.key === 'clearRoisOnly' && resetOpts.clearDirectoriesAndFields
                  return (
                    <label
                      key={item.key}
                      className="flex items-start gap-3 p-3 rounded-xl border cursor-pointer transition-colors"
                      style={{
                        background: checked ? 'var(--bg-subtle)' : 'var(--bg-surface)',
                        borderColor: checked ? 'var(--border-strong)' : 'var(--border-hairline)',
                        opacity: disabledByDir ? 0.65 : 1,
                      }}
                    >
                      <input
                        type="checkbox"
                        className="mt-1"
                        checked={disabledByDir ? true : checked}
                        disabled={disabledByDir}
                        onChange={(e) => {
                          setConfirmArm(false)
                          setResetOpts((prev) => ({ ...prev, [item.key]: e.target.checked }))
                        }}
                      />
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-1.5 font-semibold text-[12.5px]">
                            {item.icon}
                            {item.title}
                          </span>
                          <span
                            className="px-1.5 py-0.5 rounded font-mono-num text-[10.5px] shrink-0"
                            style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                          >
                            {item.badge}
                          </span>
                        </div>
                        <p className="text-[11px] mt-1 leading-relaxed" style={{ color: 'var(--text-muted)' }}>
                          {item.desc}
                        </p>
                      </div>
                    </label>
                  )
                })}
              </div>

              {canUndoReset && (
                <div
                  className="p-3 rounded-xl border flex items-center justify-between gap-2"
                  style={{ background: 'var(--accent-soft)', borderColor: 'rgba(99,102,241,0.3)' }}
                >
                  <span className="text-[12px]" style={{ color: 'var(--accent-text)' }}>
                    上次清空或导入前已自动持久化快照，可随时恢复
                  </span>
                  <button
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true)
                      try {
                        await onUndoReset()
                        setConfirmArm(false)
                      } catch (e) {
                        onError(e)
                      } finally {
                        setBusy(false)
                      }
                    }}
                    className="flex items-center gap-1 px-2.5 h-7 rounded-lg text-[11.5px] font-medium text-white shrink-0 disabled:opacity-50"
                    style={{ background: 'var(--accent)' }}
                  >
                    <RotateCcw className="w-3 h-3" />
                    恢复上次记录
                  </button>
                </div>
              )}

              <div
                className="p-3 rounded-xl border flex items-center justify-between gap-2"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="min-w-0">
                  <div className="font-semibold text-[12px]">版本升级迁移数据</div>
                  <div className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                    从旧版工具文件夹导入全部视野、ROI 选区与预览缓存
                  </div>
                </div>
                <button
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true)
                    try {
                      await onImportLegacyDirectory()
                    } catch (e) {
                      onError(e)
                    } finally {
                      setBusy(false)
                    }
                  }}
                  className="flex items-center gap-1 px-2.5 h-7 rounded-lg border text-[11.5px] font-medium shrink-0 hover:bg-[var(--bg-hover)] disabled:opacity-50"
                  style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                >
                  <Upload className="w-3 h-3" />
                  导入旧版目录…
                </button>
              </div>

              <div className="pt-2 border-t space-y-2.5" style={{ borderColor: 'var(--border-hairline)' }}>
                {!confirmArm ? (
                  <button
                    disabled={!anyResetSelected || busy}
                    onClick={() => setConfirmArm(true)}
                    className="w-full h-9 rounded-lg text-[12.5px] font-semibold text-white disabled:opacity-40 flex items-center justify-center gap-1.5"
                    style={{ background: 'var(--danger)' }}
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    清理所选内部记录…
                  </button>
                ) : (
                  <div
                    className="p-3 rounded-xl border space-y-2.5"
                    style={{ background: 'var(--danger-soft)', borderColor: 'rgba(239,68,68,0.35)' }}
                  >
                    <div className="flex items-center gap-2 text-[12px] font-semibold" style={{ color: 'var(--danger)' }}>
                      <AlertTriangle className="w-4 h-4 shrink-0" />
                      请二次确认：将立即清空已勾选的内部记录（自动保存一份恢复快照）
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        disabled={busy}
                        onClick={() => setConfirmArm(false)}
                        className="flex-1 h-8 rounded-lg border text-[12px] font-medium"
                        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                      >
                        取消
                      </button>
                      <button
                        disabled={busy}
                        onClick={async () => {
                          setBusy(true)
                          try {
                            await onExecuteReset(resetOpts)
                            setConfirmArm(false)
                            onClose()
                          } catch (e) {
                            onError(e)
                          } finally {
                            setBusy(false)
                          }
                        }}
                        className="flex-1 h-8 rounded-lg text-[12px] font-semibold text-white flex items-center justify-center gap-1 disabled:opacity-50"
                        style={{ background: 'var(--danger)' }}
                      >
                        {busy && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                        确认立即清空
                      </button>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* ================= Resources ================= */}
          {drawer === 'resources' && (
            <div className="space-y-3.5">
              {sample && (
                <div
                  className="p-3 rounded-xl border text-[11.5px] font-mono-num space-y-1"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)', color: 'var(--text-secondary)' }}
                >
                  <div>
                    Imaris 内存 {fmt(sample.imaris_ram_gb)} GB · 可用内存 {fmt(sample.available_ram_gb)} / {fmt(sample.total_ram_gb)} GB
                  </div>
                  <div>
                    C 盘可用 {fmt(sample.system_disk_free_gb)} GB · 项目盘可用 {fmt(sample.output_disk_free_gb)} GB · 缓存 {fmt(sample.cache_gb)} GB
                  </div>
                </div>
              )}

              <div className="grid grid-cols-2 gap-3">
                {[
                  { key: 'min_system_free_gb', label: 'C 盘最低可用 (GB)' },
                  { key: 'min_output_free_gb', label: '项目盘最低可用 (GB)' },
                  { key: 'min_available_ram_gb', label: '最低可用内存 (GB)' },
                  { key: 'max_cache_gb', label: '项目缓存上限 (GB)' },
                  { key: 'max_imaris_ram_gb', label: 'Imaris 内存上限 (GB)' },
                ].map((item) => (
                  <label key={item.key} className="space-y-1">
                    <span className="text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                      {item.label}
                    </span>
                    <input
                      type="number"
                      step={0.1}
                      min={0.1}
                      value={limits[item.key as keyof BackendResourcePolicy] as number}
                      onChange={(e) => setLimits({ ...limits, [item.key]: Number(e.target.value) })}
                      className="w-full h-8 px-2.5 rounded-lg border font-mono-num outline-none"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    />
                  </label>
                ))}
              </div>
              <label className="flex items-center gap-2 pt-1 cursor-pointer">
                <input
                  type="checkbox"
                  checked={limits.cleanup_intermediates}
                  onChange={(e) => setLimits({ ...limits, cleanup_intermediates: e.target.checked })}
                />
                <span>单视野核验通过并释放后自动清理可再生中间文件</span>
              </label>
              <div className="flex flex-wrap items-center gap-2 pt-2">
                <button
                  onClick={() => {
                    if (resourcesData?.presets?.low_ram_8gb) {
                      setLimits({ ...resourcesData.presets.low_ram_8gb })
                      onToast('已填入 8 GB 低配预设，请点击“保存限额”生效')
                    }
                  }}
                  className="px-2.5 h-8 rounded-lg border text-[11.5px] hover:bg-[var(--bg-hover)]"
                  style={{ borderColor: 'var(--border-hairline)' }}
                >
                  8 GB 低配预设
                </button>
                <button
                  onClick={() => {
                    if (resourcesData?.presets?.workstation) {
                      setLimits({ ...resourcesData.presets.workstation })
                      onToast('已填入工作站预设，请点击“保存限额”生效')
                    }
                  }}
                  className="px-2.5 h-8 rounded-lg border text-[11.5px] hover:bg-[var(--bg-hover)]"
                  style={{ borderColor: 'var(--border-hairline)' }}
                >
                  工作站预设
                </button>
                <button
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true)
                    try {
                      await onSaveResources(limits)
                      onClose()
                    } catch (e) {
                      onError(e)
                    } finally {
                      setBusy(false)
                    }
                  }}
                  className="ml-auto flex items-center gap-1 px-4 h-8 rounded-lg text-white font-medium disabled:opacity-50"
                  style={{ background: 'var(--accent)' }}
                >
                  <Check className="w-3.5 h-3.5" />
                  保存限额
                </button>
              </div>
            </div>
          )}

          {/* ================= Export / Import / Freeze ================= */}
          {drawer === 'export' && (
            <div className="space-y-3">
              <div
                className="p-3.5 rounded-xl border space-y-2"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="font-semibold">保存项目 JSON + CSV</div>
                <p className="text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                  保留全部草稿、已确认 ROI、视野状态和参数，保存在本工具 data/exports 目录内。
                </p>
                <div className="flex items-center gap-2">
                  <button
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true)
                      try {
                        const path = await onExportReview()
                        setExportOutput(`已保存 JSON 与 CSV：\n${path}`)
                      } catch (e) {
                        onError(e)
                      } finally {
                        setBusy(false)
                      }
                    }}
                    className="px-3 h-7 rounded-md text-[12px] font-medium text-white disabled:opacity-50"
                    style={{ background: 'var(--accent)' }}
                  >
                    保存到工具目录
                  </button>
                  <button
                    disabled={busy}
                    onClick={() => onOpenExportDir().catch(onError)}
                    className="flex items-center gap-1 px-2.5 h-7 rounded-md border text-[12px] hover:bg-[var(--bg-hover)]"
                    style={{ borderColor: 'var(--border-hairline)' }}
                  >
                    <FolderOutput className="w-3.5 h-3.5" />
                    打开导出目录
                  </button>
                </div>
              </div>

              <div
                className="p-3.5 rounded-xl border space-y-2"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="font-semibold">冻结统计交接清单</div>
                <p className="text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                  仅纳入已确认 ROI，核验源文件 SHA-256 指纹并生成不可变清单（不启动 Imaris）。
                </p>
                <button
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true)
                    try {
                      const info = await onFreezeSelection()
                      setExportOutput(info)
                    } catch (e) {
                      onError(e)
                    } finally {
                      setBusy(false)
                    }
                  }}
                  className="flex items-center gap-1.5 px-3 h-7 rounded-md text-[12px] font-medium text-white disabled:opacity-50"
                  style={{ background: 'var(--accent)' }}
                >
                  <Snowflake className="w-3.5 h-3.5" />
                  核验指纹并冻结快照
                </button>
              </div>

              <div
                className="p-3.5 rounded-xl border space-y-2"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="font-semibold">从旧版本工具文件夹一键迁移数据（推荐升级使用）</div>
                <p className="text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                  升级到新版便携包后，选择旧版工具目录（或其 data 目录），自动导入全部视野、ROI 选区框、分组规则与已生成的预览图。
                </p>
                <button
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true)
                    try {
                      const summary = await onImportLegacyDirectory()
                      if (summary) setExportOutput(summary)
                    } catch (err) {
                      onError(err)
                    } finally {
                      setBusy(false)
                    }
                  }}
                  className="flex items-center gap-1.5 px-3 h-7 rounded-md text-[12px] font-medium text-white disabled:opacity-50"
                  style={{ background: 'var(--accent)' }}
                >
                  <Upload className="w-3.5 h-3.5" />
                  从旧版本工具目录导入数据…
                </button>
              </div>

              <div
                className="p-3.5 rounded-xl border space-y-2"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="font-semibold">导入此前导出的项目 JSON</div>
                <p className="text-[11.5px]" style={{ color: 'var(--text-secondary)' }}>
                  导入选区与视野状态；导入后通道与分析方案需重新确认锁定。
                </p>
                <input
                  ref={importInputRef}
                  type="file"
                  accept=".json,application/json"
                  className="hidden"
                  onChange={async (e) => {
                    const file = e.target.files?.[0]
                    if (!file) return
                    setBusy(true)
                    try {
                      const obj = JSON.parse(await file.text())
                      await onImportReview(obj)
                      setExportOutput('已导入选区与记录。请前往「分析方案」页重新确认参数。')
                    } catch (err) {
                      onError(err)
                    } finally {
                      setBusy(false)
                      e.target.value = ''
                    }
                  }}
                />
                <button
                  disabled={busy}
                  onClick={() => importInputRef.current?.click()}
                  className="flex items-center gap-1.5 px-3 h-7 rounded-md border text-[12px] font-medium hover:bg-[var(--bg-hover)]"
                  style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                >
                  <Upload className="w-3.5 h-3.5" />
                  选择 JSON 文件导入
                </button>
              </div>

              {exportOutput && (
                <div
                  className="p-3 rounded-xl border font-mono-num text-[11.5px] whitespace-pre-wrap break-all"
                  style={{ background: 'var(--ok-soft)', borderColor: 'rgba(16,185,129,0.3)', color: 'var(--ok)' }}
                >
                  {exportOutput}
                </div>
              )}
            </div>
          )}

          {/* ================= Shortcuts ================= */}
          {drawer === 'shortcuts' && (
            <div className="space-y-1.5">
              {[
                ['Ctrl + K', '打开全局命令面板'],
                ['Ctrl + Z', '撤销上次画布 ROI 修改'],
                ['Tab', '选区禅模式（隐藏/显示四周浮卡）'],
                ['B', '画新框工具（松开自动纳入）'],
                ['V', '调整工具（选择 / 拖拽 / 8 控制点缩放）'],
                ['H / 空格', '平移荧光画布'],
                ['滚轮', '围绕鼠标位置缩放画布'],
                ['F', '适应画布窗口'],
                ['M', '切换全部 Z 最大投影 (MIP)'],
                ['Delete', '删除当前选中 ROI'],
              ].map(([k, desc]) => (
                <div
                  key={k}
                  className="flex items-center justify-between py-2 border-b"
                  style={{ borderColor: 'var(--border-hairline)' }}
                >
                  <span style={{ color: 'var(--text-secondary)' }}>{desc}</span>
                  <kbd
                    className="px-2 py-0.5 rounded border font-mono-num text-[11px]"
                    style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                  >
                    {k}
                  </kbd>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
