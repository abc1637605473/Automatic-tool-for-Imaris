import React, { useEffect, useMemo, useState } from 'react'
import {
  ArrowRight,
  CheckCircle2,
  Lock,
  ShieldCheck,
  Save,
  FileCheck2,
  AlertTriangle,
  RotateCcw,
} from 'lucide-react'
import type { BackendField, BackendMethod, DrawerType } from '../types'

interface MethodWorkspaceProps {
  method: BackendMethod
  methodWarnings?: string[]
  fields: BackendField[]
  isRunning?: boolean
  onSaveMethod: (next: BackendMethod, confirm: boolean, acknowledgeTemplateDefaults?: boolean) => Promise<void>
  onOpenDrawer: (d: DrawerType) => void
  onError: (err: unknown) => void
}

const EXAMPLE_DEFAULT_THRESHOLDS: Record<'cell' | 'compartment' | 'target', number> = {
  cell: 1200,
  compartment: 1881,
  target: 1481,
}

const ROLE_META = [
  {
    key: 'cell' as const,
    title: '细胞主体通道',
    color: '#e879f9',
    desc: '在 ROI 内建面（碎片体积直接求和），作为区室的掩膜边界。',
  },
  {
    key: 'compartment' as const,
    title: '细胞内区室通道',
    color: '#38bdf8',
    desc: '在细胞主体掩膜内建面并直接汇总碎片体积，限定溶酶体等区室。',
  },
  {
    key: 'target' as const,
    title: '待测目标通道',
    color: '#34d399',
    desc: '在区室掩膜内建 engulfed；同 ROI 原始信号建 total 计算内吞比例。',
  },
]

export const MethodWorkspace: React.FC<MethodWorkspaceProps> = ({
  method,
  methodWarnings = [],
  fields,
  isRunning = false,
  onSaveMethod,
  onOpenDrawer,
  onError,
}) => {
  const [draft, setDraft] = useState<BackendMethod>(method)
  const [dirty, setDirty] = useState(false)
  const [saving, setSaving] = useState(false)
  const [presetVerified, setPresetVerified] = useState(Boolean(method.template_defaults_acknowledged))

  useEffect(() => {
    setDraft(method)
    setDirty(false)
    setPresetVerified(Boolean(method.template_defaults_acknowledged))
  }, [method])

  const isUsingExampleDefaults =
    draft.roles.cell.threshold === EXAMPLE_DEFAULT_THRESHOLDS.cell &&
    draft.roles.compartment.threshold === EXAMPLE_DEFAULT_THRESHOLDS.compartment &&
    draft.roles.target.threshold === EXAMPLE_DEFAULT_THRESHOLDS.target

  const applyExamplePreset = () => {
    setDraft((prev) => ({
      ...prev,
      confirmed: false,
      smooth_um: 0.2,
      roles: {
        cell: { ...prev.roles.cell, protein: 'IBA1', channel: 3, threshold: 1200 },
        compartment: { ...prev.roles.compartment, protein: 'CD68', channel: 4, threshold: 1881 },
        target: { ...prev.roles.target, protein: 'MOAB2', channel: 2, threshold: 1481 },
      },
    }))
    setPresetVerified(false)
    setDirty(true)
  }

  const channelOptions = useMemo(() => {
    const sampleField = fields[0]
    const count = Math.max(4, ...fields.map((f) => f.channels?.length || 0))
    return Array.from({ length: count }, (_, i) => ({
      ch: i + 1,
      label: `Ch${i + 1} · ${sampleField?.channels?.[i] || '未读取'}`,
    }))
  }, [fields])

  const updateRole = (
    key: 'cell' | 'compartment' | 'target',
    patch: Partial<BackendMethod['roles']['cell']>
  ) => {
    setDraft((prev) => ({
      ...prev,
      confirmed: false,
      roles: {
        ...prev.roles,
        [key]: { ...prev.roles[key], ...patch },
      },
    }))
    setDirty(true)
  }

  const handleSave = async (confirm: boolean) => {
    if (isRunning) return
    const vals = Object.values(draft.roles)
    if (
      vals.some((r) => !r.protein.trim() || !Number.isFinite(r.threshold) || r.threshold < 0) ||
      !Number.isFinite(draft.smooth_um) ||
      draft.smooth_um < 0 ||
      new Set(vals.map((r) => r.channel)).size !== 3
    ) {
      onError(new Error('请检查三个角色的蛋白名、三个互不相同的通道、非负阈值与平滑值'))
      return
    }
    if (confirm && isUsingExampleDefaults && !presetVerified) {
      onError(
        new Error(
          '当前三个通道阈值仍为初始示例值 (1200 / 1881 / 1481)。请根据您的实验图像修改实际强度阈值，或在页面黄色提示栏中勾选“我已核对本批图像实际通道与上述默认阈值适用”后再确认锁定。'
        )
      )
      return
    }
    setSaving(true)
    try {
      await onSaveMethod(dirty ? { ...draft, confirmed: false } : method, confirm, presetVerified)
      setDirty(false)
    } catch (e) {
      onError(e)
    } finally {
      setSaving(false)
    }
  }

  const liveChannelWarnings = useMemo(() => {
    if (!dirty) return methodWarnings
    const list: string[] = []
    const counts = new Set(fields.map((f) => f.channels?.length || 0).filter((n) => n > 0))
    if (counts.size > 1) {
      list.push(`检测到不同视野的通道数量不一致（${Array.from(counts).sort((a, b) => a - b).join(' / ')}），请核对每个通道映射是否正确`)
    }
    const sampleCh = fields.find((f) => f.channels && f.channels.length > 0)?.channels
    if (sampleCh) {
      const norm = sampleCh.map((c) => String(c || '').trim().toLowerCase())
      for (const role of Object.values(draft.roles)) {
        const ch = role.channel
        const prot = (role.protein || '').trim()
        if (!prot || ch < 1 || ch > norm.length) continue
        const lbl = norm[ch - 1]
        if (lbl.includes('dapi') && !prot.toLowerCase().includes('dapi')) {
          list.push(`角色「${prot}」映射到 Ch${ch}（${sampleCh[ch - 1]}），疑似核染 DAPI 通道，请确认是否选错通道`)
        }
        const pLow = prot.toLowerCase()
        if (!lbl.includes(pLow)) {
          const hitIdx = norm.findIndex((x, idx) => idx + 1 !== ch && x.includes(pLow))
          if (hitIdx >= 0) {
            list.push(`角色「${prot}」当前映射到 Ch${ch}（${sampleCh[ch - 1]}），但 Ch${hitIdx + 1} 通道名称包含 ${prot}，请核对通道映射`)
          }
        }
      }
    }
    return list
  }, [dirty, methodWarnings, fields, draft.roles])

  const isConfirmed = draft.confirmed && !dirty

  return (
    <div className="flex-1 overflow-y-auto px-6 py-5 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: 'var(--accent-text)' }}>
            ANALYSIS PIPELINE
          </div>
          <h2 className="text-[20px] font-semibold tracking-tight mt-0.5">
            通道映射与串联掩膜分割方案
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={saving || isRunning}
            onClick={applyExamplePreset}
            title="一键填入 MOAB2 示例预设（IBA1 Ch3=1200, CD68 Ch4=1881, MOAB2 Ch2=1481）"
            className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-50"
            style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)', color: 'var(--text-secondary)' }}
          >
            <RotateCcw className="w-3.5 h-3.5" />
            载入示例预设
          </button>
          <button
            disabled={saving || isRunning}
            onClick={() => handleSave(false)}
            className="flex items-center gap-1.5 px-3 h-8 rounded-lg border text-[12.5px] font-medium hover:bg-[var(--bg-hover)] disabled:opacity-50"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
          >
            <Save className="w-3.5 h-3.5" />
            保存草稿
          </button>
          <button
            disabled={saving || isRunning}
            onClick={() => handleSave(true)}
            className="flex items-center gap-1.5 px-3.5 h-8 rounded-lg text-[12.5px] font-medium text-white disabled:opacity-50"
            style={{ background: 'var(--accent)' }}
          >
            <CheckCircle2 className="w-3.5 h-3.5" />
            保存并确认方案
          </button>
        </div>
      </div>

      {isRunning && <p role="status">当前批次正在运行，分析方案暂时锁定。</p>}
      {/* Status Banner */}
      <div
        className="px-4 py-2.5 rounded-xl border flex flex-col gap-2 text-[12.5px]"
        style={{
          background: isConfirmed ? 'var(--ok-soft)' : 'var(--warn-soft)',
          borderColor: isConfirmed ? 'rgba(16,185,129,0.28)' : 'rgba(245,158,11,0.28)',
          color: isConfirmed ? 'var(--ok)' : 'var(--warn)',
        }}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="flex items-center gap-2 font-medium">
            {isConfirmed ? <CheckCircle2 className="w-4 h-4 shrink-0" /> : <AlertTriangle className="w-4 h-4 shrink-0" />}
            {dirty
              ? '有未保存的方案修改。保存后需重新确认锁定才能开始批处理。'
              : isConfirmed
              ? `本方案已确认锁定${draft.confirmed_at ? `（${draft.confirmed_at.replace('T', ' ').slice(0, 19)}）` : ''}：Imaris 与 HDF5 回读严格使用下方保存的通道与阈值执行。`
              : '当前参数尚未确认锁定：请核对本批原图实际通道与荧光强度阈值，修改后点击“保存并确认方案”。'}
          </span>
          <span className="font-mono-num text-[11.5px] opacity-85 shrink-0">
            Smooth {draft.smooth_um} µm · Absolute Intensity
          </span>
        </div>
        {(!isConfirmed || !presetVerified) && isUsingExampleDefaults && (
          <label className="flex items-center gap-2 pt-1.5 border-t border-amber-500/20 text-[12px] cursor-pointer select-none">
            <input
              disabled={isRunning}
              type="checkbox"
              checked={presetVerified}
              onChange={(e) => setPresetVerified(e.target.checked)}
            />
            <span>
              <b>防误用提醒：</b>当前阈值 (1200 / 1881 / 1481) 为默认示例实验参数。若您的实验确实使用此组阈值，请勾选此项确认。
            </span>
          </label>
        )}
      </div>

      {liveChannelWarnings.length > 0 && (
        <div
          className="px-4 py-2.5 rounded-xl border space-y-1 text-[12px]"
          style={{
            background: 'var(--danger-soft)',
            borderColor: 'rgba(239,68,68,0.32)',
            color: 'var(--danger)',
          }}
        >
          <div className="flex items-center gap-2 font-semibold">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            通道映射防错提醒（请核对后再确认方案）
          </div>
          <ul className="list-disc pl-5 space-y-0.5">
            {liveChannelWarnings.map((w, idx) => (
              <li key={idx}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Horizontal Serial Masking Topology */}
      <div
        className="p-4 rounded-xl border"
        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
      >
        <div className="text-[11.5px] font-semibold uppercase tracking-wider mb-3" style={{ color: 'var(--text-muted)' }}>
          串联掩膜执行拓扑 · Serial Masking Topology
        </div>
        <div className="grid grid-cols-1 md:grid-cols-[1fr_auto_1fr_auto_1fr_auto_0.9fr] items-center gap-2.5">
          {ROLE_META.map((meta, i) => {
            const role = draft.roles[meta.key]
            const chOpt = channelOptions.find((o) => o.ch === role.channel)
            return (
              <React.Fragment key={meta.key}>
                <div
                  className="p-3 rounded-xl border"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-[12.5px] font-semibold">
                      <span className="w-2.5 h-2.5 rounded-full" style={{ background: meta.color }} />
                      {role.protein || '—'}
                    </span>
                    <span
                      className="px-1.5 py-0.5 rounded text-[10.5px] font-mono-num"
                      style={{ background: 'var(--bg-surface)', color: 'var(--text-secondary)' }}
                    >
                      Th ≥ {role.threshold}
                    </span>
                  </div>
                  <div className="text-[11px] mt-1 font-mono-num truncate" style={{ color: 'var(--text-muted)' }}>
                    {chOpt?.label || `Ch${role.channel}`}
                  </div>
                </div>
                <ArrowRight className="w-4 h-4 mx-auto hidden md:block" style={{ color: 'var(--text-muted)' }} />
                {i === 2 && (
                  <div
                    className="p-3 rounded-xl border"
                    style={{ background: 'var(--accent-soft)', borderColor: 'rgba(99,102,241,0.28)' }}
                  >
                    <div className="flex items-center gap-1.5 text-[12.5px] font-semibold" style={{ color: 'var(--accent-text)' }}>
                      <FileCheck2 className="w-4 h-4" />
                      HDF5 回读核验
                    </div>
                    <div className="text-[11px] mt-1" style={{ color: 'var(--text-secondary)' }}>
                      内吞 % + CD68/IBA1
                    </div>
                  </div>
                )}
              </React.Fragment>
            )
          })}
        </div>
      </div>

      {/* 3 Channel Mapping & Threshold Cards */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {ROLE_META.map((meta) => {
          const role = draft.roles[meta.key]
          return (
            <div
              key={meta.key}
              className="p-4 rounded-xl border space-y-3"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)', boxShadow: 'var(--shadow-sm)' }}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <span className="w-3 h-3 rounded-full" style={{ background: meta.color }} />
                  <span className="text-[13.5px] font-semibold">{meta.title}</span>
                </div>
                <span className="px-2 py-0.5 rounded-full text-[11px] font-mono-num font-semibold" style={{ background: 'var(--bg-subtle)' }}>
                  Ch{role.channel}
                </span>
              </div>

              <p className="text-[11.5px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
                {meta.desc}
              </p>

              <label className="block space-y-1 text-[12px]">
                <span style={{ color: 'var(--text-muted)' }}>蛋白标记名</span>
                <input
              disabled={isRunning}
                  value={role.protein}
                  onChange={(e) => updateRole(meta.key, { protein: e.target.value })}
                  className="w-full h-8 px-2.5 rounded-lg border outline-none"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                />
              </label>

              <label className="block space-y-1 text-[12px]">
                <span style={{ color: 'var(--text-muted)' }}>原始通道映射（1-based）</span>
                <select
              disabled={isRunning}
                  value={role.channel}
                  onChange={(e) => updateRole(meta.key, { channel: Number(e.target.value) })}
                  className="w-full h-8 px-2.5 rounded-lg border outline-none"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                >
                  {channelOptions.map((o) => (
                    <option key={o.ch} value={o.ch}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1 text-[12px]">
                <div className="flex items-center justify-between gap-2">
                  <span style={{ color: 'var(--text-muted)' }}>绝对强度阈值 (Absolute Intensity)</span>
                  {!isConfirmed && role.threshold === EXAMPLE_DEFAULT_THRESHOLDS[meta.key] && (
                    <span
                      className="px-1.5 py-0.5 rounded text-[10px] font-medium"
                      style={{ background: 'var(--warn-soft)', color: 'var(--warn)' }}
                    >
                      示例默认值
                    </span>
                  )}
                </div>
                <input
              disabled={isRunning}
                  type="number"
                  min={0}
                  step="any"
                  value={role.threshold}
                  onChange={(e) => updateRole(meta.key, { threshold: Number(e.target.value) })}
                  className="w-full h-8 px-2.5 rounded-lg border font-mono-num outline-none"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                />
              </label>
            </div>
          )
        })}
      </div>

      {/* Bottom 3-Column Rules & Protection */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div
          className="p-4 rounded-xl border space-y-3"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-center justify-between">
            <span className="text-[13px] font-semibold">建面固定规范</span>
            <Lock className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
          </div>
          <label className="flex items-center justify-between gap-2 text-[12px]">
            <span style={{ color: 'var(--text-secondary)' }}>表面平滑粒度 (µm)</span>
            <input
              disabled={isRunning}
              type="number"
              step={0.01}
              min={0}
              value={draft.smooth_um}
              onChange={(e) => {
                setDraft((prev) => ({ ...prev, confirmed: false, smooth_um: Number(e.target.value) }))
                setDirty(true)
              }}
              className="w-24 h-7 px-2 rounded-md border font-mono-num text-right outline-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
          </label>
          <ul className="space-y-1.5 text-[11.5px] pt-1" style={{ color: 'var(--text-secondary)' }}>
            <li className="flex justify-between"><span>阈值模式</span><b className="font-mono-num">Absolute Intensity</b></li>
            <li className="flex justify-between"><span>自动阈值 / 背景扣除</span><b>关闭</b></li>
            <li className="flex justify-between"><span>Split Touching Objects</span><b>关闭</b></li>
            <li className="flex justify-between"><span>多碎片体积汇总</span><b>直接求和 + HDF5 核验</b></li>
          </ul>
        </div>

        <div
          className="p-4 rounded-xl border space-y-2.5"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="text-[13px] font-semibold">实验规范记录</div>
          <label className="block space-y-1 text-[11.5px]">
            <span style={{ color: 'var(--text-muted)' }}>选区纳入规则</span>
            <textarea
              rows={2}
              value={draft.selection_rule || ''}
              onChange={(e) => {
                setDraft((prev) => ({ ...prev, selection_rule: e.target.value }))
                setDirty(true)
              }}
              className="w-full p-2 rounded-lg border outline-none resize-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
          </label>
          <label className="block space-y-1 text-[11.5px]">
            <span style={{ color: 'var(--text-muted)' }}>参数标定依据</span>
            <textarea
              rows={2}
              value={draft.parameter_note || ''}
              onChange={(e) => {
                setDraft((prev) => ({ ...prev, parameter_note: e.target.value }))
                setDirty(true)
              }}
              className="w-full p-2 rounded-lg border outline-none resize-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
          </label>
        </div>

        <div
          className="p-4 rounded-xl border flex flex-col justify-between gap-3"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-[13px] font-semibold">
              <ShieldCheck className="w-4 h-4 text-emerald-500" />
              资源与缓存安全守护
            </div>
            <p className="text-[12px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
              批处理期间持续监控 C 盘、项目盘、系统可用内存与 Imaris 占用；单视野 HDF5 核验通过并释放后自动清理可再生中间文件。
            </p>
          </div>
          <button
            onClick={() => onOpenDrawer('resources')}
            className="w-full h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)]"
            style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
          >
            配置资源与缓存限额 →
          </button>
        </div>
      </div>
    </div>
  )
}
