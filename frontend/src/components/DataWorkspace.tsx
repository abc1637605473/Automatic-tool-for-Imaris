import React, { useEffect, useMemo, useState } from 'react'
import {
  FolderPlus,
  Search,
  CheckSquare,
  Square,
  Sparkles,
  FolderOpen,
  RefreshCw,
  AlertCircle,
  Layers,
  X,
  PencilLine,
  ShieldCheck,
  Trash2,
  Star,
  Wand2,
  Check,
} from 'lucide-react'
import type {
  BackendDirectory,
  BackendField,
  BackendSample,
  BackendSampleConfig,
  BackendSamplePreviewResponse,
  BackendSampleReviewSummary,
  DrawerType,
  OrgMode,
} from '../types'
import { fieldEffectiveStatus } from '../utils/roiMath'
import { STATUS_META } from '../constants/statusMeta'

interface DataWorkspaceProps {
  fields: BackendField[]
  directories: BackendDirectory[]
  sampleConfig: BackendSampleConfig
  sampleReviewSummary?: BackendSampleReviewSummary
  batchStatuses: Map<string, string>
  activeFieldId: string
  onOrgModeChange: (m: OrgMode) => Promise<void>
  onSaveSampleConfig: (cfg: BackendSampleConfig) => Promise<void>
  onSaveSampleManual: (fieldId: string, sample: BackendSample, primary: boolean) => Promise<void>
  onBatchAssign: (payload: {
    ids: string[]
    group: string
    mouse_id: string
    section_id: string
    auto_field_id: boolean
  }) => Promise<void>
  onPreviewSamples: (scope: 'pending' | 'current' | 'all', group: string) => Promise<BackendSamplePreviewResponse>
  onApplySamplePreview: (previewId: string, ids: string[]) => Promise<void>
  onScanDirectory: (id: string) => Promise<void>
  onRemoveDirectory: (id: string) => Promise<void>
  onJumpToField: (id: string) => void
  onOpenDirectories: () => void
  onOpenDrawer: (d: DrawerType) => void
  onToast: (msg: string) => void
  onError: (err: unknown) => void
}

type EditableCol = 'group' | 'mouse_id' | 'section_id' | 'field_id'

export const DataWorkspace: React.FC<DataWorkspaceProps> = ({
  fields,
  directories,
  sampleConfig,
  sampleReviewSummary,
  batchStatuses,
  onOrgModeChange,
  onSaveSampleConfig,
  onSaveSampleManual,
  onBatchAssign,
  onPreviewSamples,
  onApplySamplePreview,
  onScanDirectory,
  onRemoveDirectory,
  onJumpToField,
  onOpenDirectories,
  onOpenDrawer,
  onToast,
  onError,
}) => {
  const [subTab, setSubTab] = useState<'samples' | 'directories' | 'rules'>('samples')
  const [filter, setFilter] = useState<'all' | 'missing' | 'alternative' | 'ungrouped'>('all')
  const [search, setSearch] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [editingCell, setEditingCell] = useState<{ id: string; col: EditableCol } | null>(null)
  const [busy, setBusy] = useState(false)

  // Floating bulk assign controls
  const [bulkGroup, setBulkGroup] = useState('')
  const [bulkMouse, setBulkMouse] = useState('')
  const [bulkSection, setBulkSection] = useState('')
  const [bulkAutoField, setBulkAutoField] = useState(true)

  // Naming rules state synced with backend sample_config
  const [groupText, setGroupText] = useState(sampleConfig.groups.join('\n'))
  const [separator, setSeparator] = useState(sampleConfig.separator)
  const [mouseParts, setMouseParts] = useState(sampleConfig.mouse_parts)
  const [groupInName, setGroupInName] = useState(sampleConfig.group_in_name)
  const [allowlistText, setAllowlistText] = useState((sampleConfig.mouse_allowlist || []).join('\n'))
  const [sectionMax, setSectionMax] = useState(sampleConfig.section_max ?? '')
  const [fieldMax, setFieldMax] = useState(sampleConfig.field_max ?? '')

  // Preview / Apply recognition state
  const [previewScope, setPreviewScope] = useState<'pending' | 'current' | 'all'>('pending')
  const [previewGroup, setPreviewGroup] = useState('')
  const [previewPlan, setPreviewPlan] = useState<BackendSamplePreviewResponse | null>(null)
  const [previewChecked, setPreviewChecked] = useState<string[]>([])

  useEffect(() => {
    setGroupText(sampleConfig.groups.join('\n'))
    setSeparator(sampleConfig.separator)
    setMouseParts(sampleConfig.mouse_parts)
    setGroupInName(sampleConfig.group_in_name)
    setAllowlistText((sampleConfig.mouse_allowlist || []).join('\n'))
    setSectionMax(sampleConfig.section_max ?? '')
    setFieldMax(sampleConfig.field_max ?? '')
    setPreviewPlan(null)
  }, [sampleConfig])

  const groups = sampleConfig.groups
  const orgMode = sampleConfig.organization_mode || 'hierarchy'

  const stats = useMemo(() => {
    const eligible = sampleReviewSummary?.eligible_fields ?? fields.filter((f) => f.sample_review?.eligible).length
    const missing = sampleReviewSummary?.pending_fields ?? fields.filter((f) => f.sample_review?.needs_review).length
    const alt = sampleReviewSummary?.alternative_fields ?? fields.filter((f) => f.sample_review?.source_alternative).length
    const mice = new Set(
      fields
        .filter((f) => f.sample_review?.eligible && f.sample.mouse_id)
        .map((f) => `${f.sample.group}:${f.sample.mouse_id}`)
    ).size
    const unspecified = fields.filter((f) => f.sample_review?.eligible && !f.sample.mouse_id.trim()).length
    return { total: fields.length, eligible, missing, alt, mice, unspecified }
  }, [fields, sampleReviewSummary])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return [...fields]
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }))
      .filter((f) => {
        if (filter === 'missing' && !f.sample_review?.needs_review) return false
        if (filter === 'alternative' && !f.sample_review?.source_alternative) return false
        if (filter === 'ungrouped' && f.sample.group.trim()) return false
        if (!q) return true
        return `${f.name} ${f.path} ${f.sample.group} ${f.sample.mouse_id} ${f.sample.section_id} ${f.sample.field_id}`
          .toLowerCase()
          .includes(q)
      })
  }, [fields, filter, search])

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const toggleAll = () => {
    if (selectedIds.length === filtered.length) setSelectedIds([])
    else setSelectedIds(filtered.map((f) => f.id))
  }

  const commitInlineCell = async (f: BackendField, col: EditableCol, rawVal: string) => {
    const val = rawVal.trim()
    setEditingCell(null)
    if (val === (f.sample[col] || '')) return
    const nextSample: BackendSample = { ...f.sample, [col]: val }
    setBusy(true)
    try {
      await onSaveSampleManual(f.id, nextSample, false)
    } catch (e) {
      onError(e)
    } finally {
      setBusy(false)
    }
  }

  const applyBulk = async () => {
    if (selectedIds.length === 0) return
    if (!bulkGroup.trim() && !bulkMouse.trim() && !bulkSection.trim() && !bulkAutoField) {
      onToast('请至少填写一项要批量修改的信息或勾选自动编号')
      return
    }
    setBusy(true)
    try {
      await onBatchAssign({
        ids: selectedIds,
        group: bulkGroup,
        mouse_id: bulkMouse.trim(),
        section_id: bulkSection.trim(),
        auto_field_id: bulkAutoField,
      })
      setSelectedIds([])
      setBulkGroup('')
      setBulkMouse('')
      setBulkSection('')
    } catch (e) {
      onError(e)
    } finally {
      setBusy(false)
    }
  }

  const buildConfigFromForm = (): BackendSampleConfig => ({
    groups: groupText
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean),
    separator,
    mouse_parts: Number(mouseParts) || 2,
    group_in_name: groupInName,
    mouse_allowlist: allowlistText
      .split(/[\r\n,，]+/)
      .map((s) => s.trim())
      .filter(Boolean),
    section_max: sectionMax === '' ? null : Number(sectionMax),
    field_max: fieldMax === '' ? null : Number(fieldMax),
    organization_mode: orgMode,
  })

  const renderInlineCell = (f: BackendField, col: EditableCol, placeholder: string) => {
    const isEditing = editingCell?.id === f.id && editingCell?.col === col
    const val = f.sample[col] || ''

    if (isEditing) {
      if (col === 'group' && groups.length > 0) {
        return (
          <select
            autoFocus
            value={val}
            onClick={(e) => e.stopPropagation()}
            onChange={(e) => commitInlineCell(f, 'group', e.target.value)}
            onBlur={() => setEditingCell(null)}
            className="h-7 px-2 rounded-md border text-[12px] outline-none"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--accent)', color: 'var(--text-primary)' }}
          >
            <option value="">未分组</option>
            {groups.map((g) => (
              <option key={g} value={g}>
                {g}
              </option>
            ))}
          </select>
        )
      }
      return (
        <input
          autoFocus
          defaultValue={val}
          onClick={(e) => e.stopPropagation()}
          onBlur={(e) => commitInlineCell(f, col, e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commitInlineCell(f, col, (e.target as HTMLInputElement).value)
            else if (e.key === 'Escape') setEditingCell(null)
          }}
          placeholder={placeholder}
          className="h-7 w-24 px-2 rounded-md border text-[12px] font-mono-num outline-none"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--accent)', color: 'var(--text-primary)' }}
        />
      )
    }

    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation()
          setEditingCell({ id: f.id, col })
        }}
        title="单击直接原地编辑并保存校验"
        className="group inline-flex items-center gap-1.5 px-2 py-1 -mx-2 rounded-md transition-colors hover:bg-[var(--bg-subtle)] text-left"
      >
        {col === 'group' ? (
          val ? (
            <span
              className="px-2 py-0.5 rounded-md text-[11.5px] font-medium"
              style={{ background: 'var(--bg-subtle)', color: 'var(--text-primary)' }}
            >
              {val}
            </span>
          ) : (
            <span className="text-[12px]" style={{ color: 'var(--danger)' }}>
              + 选择组别
            </span>
          )
        ) : val ? (
          <span className="font-mono-num">{val}</span>
        ) : (
          <span className="text-[11.5px] opacity-65" style={{ color: 'var(--danger)' }}>
            + {placeholder}
          </span>
        )}
        <PencilLine className="w-3 h-3 opacity-0 group-hover:opacity-60 transition-opacity" />
      </button>
    )
  }

  return (
    <div className="relative flex-1 overflow-y-auto px-6 py-5 space-y-5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wider" style={{ color: 'var(--accent-text)' }}>
              DATA GOVERNANCE · INLINE SAMPLE REGISTRY
            </span>
            <span
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10.5px] font-medium"
              style={{ background: 'var(--ok-soft)', color: 'var(--ok)' }}
            >
              <ShieldCheck className="w-3 h-3" />
              原图只读登记
            </span>
          </div>
          <h2 className="text-[20px] font-semibold tracking-tight mt-0.5">
            数据目录、实验组与样本核对
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div
            className="flex items-center p-0.5 rounded-lg border text-[12px]"
            style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
          >
            <button
              disabled={busy}
              onClick={() => onOrgModeChange('hierarchy').catch(onError)}
              className="px-2.5 py-1 rounded-md font-medium transition-all"
              style={{
                background: orgMode === 'hierarchy' ? 'var(--bg-surface)' : 'transparent',
                color: orgMode === 'hierarchy' ? 'var(--text-primary)' : 'var(--text-secondary)',
                boxShadow: orgMode === 'hierarchy' ? 'var(--shadow-sm)' : 'none',
              }}
            >
              ① 按组/鼠层级
            </button>
            <button
              disabled={busy}
              onClick={() => onOrgModeChange('filename_order').catch(onError)}
              className="px-2.5 py-1 rounded-md font-medium transition-all"
              style={{
                background: orgMode === 'filename_order' ? 'var(--bg-surface)' : 'transparent',
                color: orgMode === 'filename_order' ? 'var(--text-primary)' : 'var(--text-secondary)',
                boxShadow: orgMode === 'filename_order' ? 'var(--shadow-sm)' : 'none',
              }}
            >
              ② 文件名顺序直跑
            </button>
          </div>
          <button
            onClick={() => onOpenDrawer('reset')}
            className="flex items-center gap-1.5 px-3 h-8 rounded-lg border text-[12.5px] font-medium hover:bg-[var(--danger-soft)]"
            style={{ borderColor: 'var(--border-hairline)', color: 'var(--danger)' }}
          >
            <Trash2 className="w-3.5 h-3.5" />
            清理 / 重置
          </button>
          <button
            onClick={onOpenDirectories}
            className="flex items-center gap-1.5 px-3 h-8 rounded-lg text-[12.5px] font-medium text-white hover:opacity-90"
            style={{ background: 'var(--accent)' }}
          >
            <FolderPlus className="w-3.5 h-3.5" />
            添加目录 / 文件
          </button>
        </div>
      </div>

      {/* 4 Crisp KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        {[
          { label: '登记视野', value: stats.total, sub: `${directories.length} 个已登记目录 · ${groups.length} 个实验组`, tone: 'default' },
          { label: '样本信息通过', value: stats.eligible, sub: orgMode === 'filename_order' && stats.unspecified
            ? `${stats.unspecified} 个文件的动物身份未指定` : `涉及 ${stats.mice} 只独立小鼠`, tone: 'ok' },
          {
            label: '待核对 · 暂不统计',
            value: stats.missing,
            sub: stats.missing > 0 ? '点击下方单元格直接原地补全' : '全部命名规范已通过',
            tone: stats.missing > 0 ? 'danger' : 'ok',
          },
          { label: '重复来源 · 不参与', value: stats.alt, sub: '可点“主来源”切换统计文件', tone: 'default' },
        ].map((k) => (
          <div
            key={k.label}
            className="p-4 rounded-xl border"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)', boxShadow: 'var(--shadow-sm)' }}
          >
            <div className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              {k.label}
            </div>
            <div
              className="text-[26px] font-semibold font-mono-num tracking-tight mt-1"
              style={{
                color: k.tone === 'danger' ? 'var(--danger)' : k.tone === 'ok' ? 'var(--ok)' : 'var(--text-primary)',
              }}
            >
              {k.value}
            </div>
            <div className="text-[11px] mt-1" style={{ color: 'var(--text-muted)' }}>
              {k.sub}
            </div>
          </div>
        ))}
      </div>

      {/* Sub-Tabs */}
      <div className="flex items-center gap-1 border-b" style={{ borderColor: 'var(--border-hairline)' }}>
        {(
          [
            { id: 'samples', label: '样本内联编辑表', badge: stats.missing || undefined },
            { id: 'directories', label: '已保存的数据目录', badge: directories.length },
            { id: 'rules', label: '实验组与命名规则' },
          ] as const
        ).map((t) => {
          const active = subTab === t.id
          return (
            <button
              key={t.id}
              onClick={() => setSubTab(t.id)}
              className="relative px-3.5 py-2.5 text-[13px] font-medium flex items-center gap-2 transition-colors"
              style={{ color: active ? 'var(--accent-text)' : 'var(--text-secondary)' }}
            >
              {t.label}
              {'badge' in t && t.badge !== undefined && (
                <span
                  className="px-1.5 py-0.2 rounded-full text-[10.5px] font-mono-num"
                  style={{
                    background: t.id === 'samples' && stats.missing > 0 ? 'var(--danger-soft)' : 'var(--bg-subtle)',
                    color: t.id === 'samples' && stats.missing > 0 ? 'var(--danger)' : 'var(--text-secondary)',
                  }}
                >
                  {t.badge}
                </span>
              )}
              {active && (
                <span className="absolute bottom-0 left-2 right-2 h-0.5 rounded-full" style={{ background: 'var(--accent)' }} />
              )}
            </button>
          )
        })}
      </div>

      {/* Sub-Tab 1: Twenty-style Inline Editable Table */}
      {subTab === 'samples' && (
        <div
          className="rounded-xl border overflow-hidden"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div
            className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 border-b"
            style={{ borderColor: 'var(--border-hairline)' }}
          >
            <div className="flex flex-wrap items-center gap-2">
              {(
                [
                  { id: 'all', label: `全部 (${fields.length})` },
                  { id: 'missing', label: `仅待核对 (${stats.missing})` },
                  { id: 'alternative', label: `重复来源 (${stats.alt})` },
                  { id: 'ungrouped', label: '未填实验组' },
                ] as const
              ).map((f) => (
                <button
                  key={f.id}
                  onClick={() => setFilter(f.id)}
                  className="px-2.5 py-1 rounded-md text-[12px] font-medium transition-colors"
                  style={{
                    background: filter === f.id ? 'var(--accent-soft)' : 'var(--bg-subtle)',
                    color: filter === f.id ? 'var(--accent-text)' : 'var(--text-secondary)',
                  }}
                >
                  {f.label}
                </button>
              ))}
            </div>
            <div
              className="flex items-center gap-1.5 px-2.5 h-8 rounded-lg border w-64"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              <Search className="w-3.5 h-3.5" style={{ color: 'var(--text-muted)' }} />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜索文件名 / 路径 / 组别 / 鼠号"
                className="flex-1 bg-transparent outline-none text-[12px]"
              />
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse text-[12.5px]">
              <thead>
                <tr
                  className="border-b text-[11px] uppercase tracking-wider"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}
                >
                  <th className="py-2.5 pl-4 pr-2 w-10">
                    <button
                      onClick={toggleAll}
                      aria-label="全选或取消全选当前列表视野"
                      title="全选 / 取消全选"
                      className="flex items-center"
                    >
                      {selectedIds.length === filtered.length && filtered.length > 0 ? (
                        <CheckSquare className="w-4 h-4 text-indigo-500" />
                      ) : (
                        <Square className="w-4 h-4" />
                      )}
                    </button>
                  </th>
                  <th className="py-2.5 px-3 font-medium">视野文件</th>
                  <th className="py-2.5 px-3 font-medium">实验组</th>
                  <th className="py-2.5 px-3 font-medium">小鼠编号</th>
                  <th className="py-2.5 px-3 font-medium">脑片</th>
                  <th className="py-2.5 px-3 font-medium">视野</th>
                  <th className="py-2.5 px-3 font-medium">ROI</th>
                  <th className="py-2.5 px-3 font-medium">状态</th>
                  <th className="py-2.5 pr-4 pl-3 text-right font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((f) => {
                  const checked = selectedIds.includes(f.id)
                  const eff = fieldEffectiveStatus(f, batchStatuses)
                  const meta = STATUS_META[eff]
                  const reasons = f.sample_review?.reasons || []
                  const isDupNonPrimary =
                    (f.sample_review?.duplicate_ids?.length || 0) > 1 && f.sample_review?.primary_id !== f.id
                  return (
                    <tr
                      key={f.id}
                      onClick={() => toggleSelect(f.id)}
                      className="border-b cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                      style={{
                        borderColor: 'var(--border-hairline)',
                        background: checked ? 'var(--accent-soft)' : 'transparent',
                      }}
                    >
                      <td className="py-2.5 pl-4 pr-2">
                        {checked ? <CheckSquare className="w-4 h-4 text-indigo-500" /> : <Square className="w-4 h-4 opacity-40" />}
                      </td>
                      <td className="py-2.5 px-3">
                        <div className="font-medium font-mono-num" title={f.path}>
                          {f.name}
                        </div>
                        {reasons.length > 0 && (
                          <div className="flex items-center gap-1 text-[11px] mt-0.5" style={{ color: 'var(--danger)' }}>
                            <AlertCircle className="w-3 h-3 shrink-0" />
                            {reasons.join('；')}
                          </div>
                        )}
                      </td>
                      <td className="py-2.5 px-3">{renderInlineCell(f, 'group', '组别')}</td>
                      <td className="py-2.5 px-3">{renderInlineCell(f, 'mouse_id', '鼠号')}</td>
                      <td className="py-2.5 px-3">{renderInlineCell(f, 'section_id', '脑片')}</td>
                      <td className="py-2.5 px-3">{renderInlineCell(f, 'field_id', '视野')}</td>
                      <td className="py-2.5 px-3 font-mono-num">{f.rois.length}</td>
                      <td className="py-2.5 px-3">
                        <span
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium"
                          style={{ background: meta.badgeBg, color: meta.badgeText }}
                        >
                          <span
                            aria-hidden="true"
                            className="inline-flex items-center justify-center w-3 text-[11px] leading-none font-bold"
                            style={{ color: meta.dot }}
                          >
                            {meta.glyph}
                          </span>
                          {meta.label}
                        </span>
                      </td>
                      <td className="py-2.5 pr-4 pl-3 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          {isDupNonPrimary && (
                            <button
                              disabled={busy}
                              onClick={async (e) => {
                                e.stopPropagation()
                                setBusy(true)
                                try {
                                  await onSaveSampleManual(f.id, f.sample, true)
                                } catch (err) {
                                  onError(err)
                                } finally {
                                  setBusy(false)
                                }
                              }}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded-md border text-[11px]"
                              style={{ borderColor: 'var(--border-hairline)', color: 'var(--ok)' }}
                            >
                              <Star className="w-3 h-3" />
                              使用此文件
                            </button>
                          )}
                          <button
                            onClick={(e) => {
                              e.stopPropagation()
                              onJumpToField(f.id)
                            }}
                            className="px-2.5 py-1 rounded-md border text-[11.5px] hover:bg-[var(--bg-surface)]"
                            style={{ borderColor: 'var(--border-hairline)' }}
                          >
                            去选区
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
                {filtered.length === 0 && (
                  <tr>
                    <td colSpan={9} className="py-10 text-center text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
                      {fields.length === 0 ? '尚未添加图像目录或文件，请点击右上角「添加目录 / 文件」' : '当前筛选条件下没有匹配的视野'}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Sub-Tab 2: Directories */}
      {subTab === 'directories' && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
          {directories.map((d) => (
            <div
              key={d.id}
              className="p-4 rounded-xl border flex flex-col justify-between gap-3"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-start gap-2.5 min-w-0">
                  <div
                    className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0"
                    style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                  >
                    <FolderOpen className="w-4 h-4" />
                  </div>
                  <div className="min-w-0">
                    <div className="text-[12.5px] font-mono-num font-medium break-all">{d.path}</div>
                    <div className="flex flex-wrap items-center gap-2 mt-1.5 text-[11px]" style={{ color: 'var(--text-muted)' }}>
                      <span>
                        {d.group_mode === 'subfolder'
                          ? '按子文件夹自动分组'
                          : d.group
                          ? `整目录组：${d.group}`
                          : '按文件名识别'}
                      </span>
                      <span>·</span>
                      <span>{d.formats.map((x) => x.replace('.', '').toUpperCase()).join(' / ')}</span>
                      <span>·</span>
                      <span>{d.recursive ? '含子目录' : '仅当前层'}</span>
                    </div>
                  </div>
                </div>
                {d.last_scan && (
                  <span
                    className="px-2 py-0.5 rounded-full text-[11px] font-mono-num shrink-0"
                    style={{ background: 'var(--bg-subtle)', color: 'var(--text-primary)' }}
                  >
                    {d.last_scan.found} 文件
                  </span>
                )}
              </div>
              <div
                className="pt-2.5 border-t flex items-center justify-between text-[11.5px]"
                style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-muted)' }}
              >
                <span>
                  {d.last_scan
                    ? `上次扫描：${d.last_scan.scanned_at.replace('T', ' ').slice(0, 19)}（新增 ${d.last_scan.added}）`
                    : '尚未扫描'}
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    onClick={() => onScanDirectory(d.id).catch(onError)}
                    className="flex items-center gap-1 px-2.5 py-1 rounded-md border hover:bg-[var(--bg-hover)]"
                    style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-primary)' }}
                  >
                    <RefreshCw className="w-3 h-3" />
                    增量扫描
                  </button>
                  <button
                    onClick={() => onRemoveDirectory(d.id).catch(onError)}
                    className="p-1.5 rounded-md border hover:bg-[var(--danger-soft)]"
                    style={{ borderColor: 'var(--border-hairline)', color: 'var(--danger)' }}
                    title="移除目录记录（不删磁盘原图）"
                    aria-label={`移除目录 ${d.path}`}
                  >
                    <Trash2 className="w-3 h-3" />
                  </button>
                </div>
              </div>
            </div>
          ))}
          {directories.length === 0 && (
            <div
              className="col-span-full py-12 rounded-xl border text-center space-y-2"
              style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
            >
              <div className="text-[13px] font-medium" style={{ color: 'var(--text-secondary)' }}>
                尚未登记数据目录
              </div>
              <button
                onClick={onOpenDirectories}
                className="inline-flex items-center gap-1.5 px-4 h-8 rounded-lg text-[12px] font-medium text-white"
                style={{ background: 'var(--accent)' }}
              >
                <FolderPlus className="w-3.5 h-3.5" />
                添加数据目录
              </button>
            </div>
          )}
        </div>
      )}

      {/* Sub-Tab 3: Rules + Preview/Apply Recognition */}
      {subTab === 'rules' && (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div
            className="p-5 rounded-xl border space-y-4"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
          >
            <div className="flex items-center gap-2 text-[14px] font-semibold">
              <Layers className="w-4 h-4 text-indigo-500" />
              实验组清单与文件名解析规则
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-[12.5px]">
              <label className="space-y-1.5">
                <span className="font-medium">实验组（每行一组，按序展示）</span>
                <textarea
                  rows={6}
                  value={groupText}
                  onChange={(e) => {
                    setGroupText(e.target.value)
                    setPreviewPlan(null)
                  }}
                  className="w-full p-2.5 rounded-lg border font-mono-num outline-none"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                />
              </label>
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-2.5">
                  <label className="space-y-1">
                    <span style={{ color: 'var(--text-secondary)' }}>分隔符</span>
                    <select
                      value={separator}
                      onChange={(e) => {
                        setSeparator(e.target.value)
                        setPreviewPlan(null)
                      }}
                      className="w-full h-8 px-2 rounded-lg border outline-none"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    >
                      <option value="-">连字符 -</option>
                      <option value="_">下划线 _</option>
                    </select>
                  </label>
                  <label className="space-y-1">
                    <span style={{ color: 'var(--text-secondary)' }}>鼠号段数</span>
                    <input
                      type="number"
                      min={1}
                      max={6}
                      value={mouseParts}
                      onChange={(e) => {
                        setMouseParts(Number(e.target.value))
                        setPreviewPlan(null)
                      }}
                      className="w-full h-8 px-2 rounded-lg border font-mono-num outline-none"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span style={{ color: 'var(--text-secondary)' }}>脑片上限（可选）</span>
                    <input
                      type="number"
                      min={1}
                      value={sectionMax}
                      onChange={(e) => {
                        setSectionMax(e.target.value)
                        setPreviewPlan(null)
                      }}
                      placeholder="不限"
                      className="w-full h-8 px-2 rounded-lg border font-mono-num outline-none"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    />
                  </label>
                  <label className="space-y-1">
                    <span style={{ color: 'var(--text-secondary)' }}>视野上限（可选）</span>
                    <input
                      type="number"
                      min={1}
                      value={fieldMax}
                      onChange={(e) => {
                        setFieldMax(e.target.value)
                        setPreviewPlan(null)
                      }}
                      placeholder="不限"
                      className="w-full h-8 px-2 rounded-lg border font-mono-num outline-none"
                      style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                    />
                  </label>
                </div>
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={groupInName}
                    onChange={(e) => {
                      setGroupInName(e.target.checked)
                      setPreviewPlan(null)
                    }}
                  />
                  <span>文件名开头包含完整实验组名</span>
                </label>
              </div>
            </div>
            <label className="block space-y-1 text-[12px]">
              <span style={{ color: 'var(--text-secondary)' }}>允许的小鼠白名单（可选，每行或逗号分隔）</span>
              <textarea
                rows={2}
                value={allowlistText}
                onChange={(e) => {
                  setAllowlistText(e.target.value)
                  setPreviewPlan(null)
                }}
                placeholder="留空表示不限制"
                className="w-full p-2 rounded-lg border font-mono-num outline-none"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              />
            </label>
            <div className="pt-1 flex justify-end">
              <button
                disabled={busy}
                onClick={async () => {
                  setBusy(true)
                  try {
                    await onSaveSampleConfig(buildConfigFromForm())
                  } catch (e) {
                    onError(e)
                  } finally {
                    setBusy(false)
                  }
                }}
                className="px-4 h-8 rounded-lg text-[12.5px] font-medium text-white disabled:opacity-60"
                style={{ background: 'var(--accent)' }}
              >
                保存实验组与规则
              </button>
            </div>
          </div>

          {/* Preview & Apply Batch Recognition */}
          <div
            className="p-5 rounded-xl border space-y-4 flex flex-col"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
          >
            <div className="flex items-center gap-2 text-[14px] font-semibold">
              <Wand2 className="w-4 h-4 text-emerald-500" />
              按文件名规则批量识别（先预览再应用）
            </div>
            <p className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
              保存左侧规则后点击“预览识别”，确认映射无误再点击“应用勾选”。预览只读不修改已有选区。
            </p>
            <div className="flex flex-wrap items-center gap-2 text-[12px]">
              <select
                value={previewScope}
                onChange={(e) => {
                  setPreviewScope(e.target.value as 'pending' | 'current' | 'all')
                  setPreviewPlan(null)
                }}
                className="h-8 px-2.5 rounded-lg border outline-none"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <option value="pending">仅待核对视野</option>
                <option value="current">仅当前选中视野</option>
                <option value="all">全部视野</option>
              </select>
              <select
                value={previewGroup}
                onChange={(e) => {
                  setPreviewGroup(e.target.value)
                  setPreviewPlan(null)
                }}
                className="h-8 px-2.5 rounded-lg border outline-none"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <option value="">按文件名识别组别</option>
                {groups.map((g) => (
                  <option key={g} value={g}>
                    指定组别：{g}
                  </option>
                ))}
              </select>
              <button
                disabled={busy}
                onClick={async () => {
                  setBusy(true)
                  try {
                    const plan = await onPreviewSamples(previewScope, previewGroup)
                    setPreviewPlan(plan)
                    setPreviewChecked(plan.rows.map((r) => r.id))
                  } catch (e) {
                    onError(e)
                  } finally {
                    setBusy(false)
                  }
                }}
                className="px-3 h-8 rounded-lg border font-medium hover:bg-[var(--bg-hover)]"
                style={{ borderColor: 'var(--border-hairline)' }}
              >
                预览识别
              </button>
              <button
                disabled={busy || !previewPlan || previewChecked.length === 0}
                onClick={async () => {
                  if (!previewPlan) return
                  setBusy(true)
                  try {
                    await onApplySamplePreview(previewPlan.id, previewChecked)
                    setPreviewPlan(null)
                    setPreviewChecked([])
                  } catch (e) {
                    onError(e)
                  } finally {
                    setBusy(false)
                  }
                }}
                className="ml-auto flex items-center gap-1 px-3.5 h-8 rounded-lg text-white font-medium disabled:opacity-40"
                style={{ background: 'var(--ok)' }}
              >
                <Check className="w-3.5 h-3.5" />
                应用勾选 ({previewChecked.length})
              </button>
            </div>

            <div className="flex-1 min-h-[160px] max-h-64 overflow-y-auto rounded-lg border p-2 text-[11.5px]" style={{ borderColor: 'var(--border-hairline)', background: 'var(--bg-subtle)' }}>
              {!previewPlan ? (
                <div className="h-full flex items-center justify-center" style={{ color: 'var(--text-muted)' }}>
                  点击“预览识别”查看逐文件解析对比结果
                </div>
              ) : previewPlan.rows.length === 0 ? (
                <div className="h-full flex items-center justify-center" style={{ color: 'var(--text-muted)' }}>
                  当前范围内没有可预览的视野
                </div>
              ) : (
                <div className="space-y-1.5">
                  {previewPlan.rows.map((r) => {
                    const checked = previewChecked.includes(r.id)
                    return (
                      <label
                        key={r.id}
                        className="flex items-start gap-2 p-2 rounded-lg border cursor-pointer"
                        style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) =>
                            setPreviewChecked((prev) =>
                              e.target.checked ? [...prev, r.id] : prev.filter((x) => x !== r.id)
                            )
                          }
                          className="mt-0.5"
                        />
                        <div className="flex-1 min-w-0">
                          <div className="font-mono-num font-medium truncate">{r.name}</div>
                          <div className="font-mono-num text-[11px] mt-0.5" style={{ color: 'var(--text-secondary)' }}>
                            {[r.sample.group || '—', r.sample.mouse_id || '—', r.sample.section_id || '—', r.sample.field_id || '—'].join(' / ')}
                          </div>
                          {r.review.needs_review && (
                            <div className="text-[10.5px] mt-0.5" style={{ color: 'var(--danger)' }}>
                              {r.review.reasons.join('；')}
                            </div>
                          )}
                        </div>
                      </label>
                    )
                  })}
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Contextual Floating Bulk Bar */}
      {selectedIds.length > 0 && (
        <div className="fixed bottom-12 left-1/2 -translate-x-1/2 z-30">
          <div
            className="flex flex-wrap items-center gap-2.5 px-4 py-2.5 rounded-2xl border"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--accent)', boxShadow: 'var(--shadow-float)' }}
          >
            <span
              className="flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[12px] font-semibold"
              style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
            >
              <Sparkles className="w-3.5 h-3.5" />
              已勾选 {selectedIds.length} 项
            </span>
            <select
              value={bulkGroup}
              onChange={(e) => setBulkGroup(e.target.value)}
              className="h-8 px-2.5 rounded-lg border text-[12px] outline-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              <option value="">实验组（不改）</option>
              {groups.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
            <input
              value={bulkMouse}
              onChange={(e) => setBulkMouse(e.target.value)}
              placeholder="鼠号如 M03"
              className="h-8 w-24 px-2.5 rounded-lg border text-[12px] font-mono-num outline-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
            <input
              value={bulkSection}
              onChange={(e) => setBulkSection(e.target.value)}
              placeholder="脑片如 1"
              className="h-8 w-20 px-2.5 rounded-lg border text-[12px] font-mono-num outline-none"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            />
            <label className="flex items-center gap-1.5 text-[11.5px] cursor-pointer px-1">
              <input
                type="checkbox"
                checked={bulkAutoField}
                onChange={(e) => setBulkAutoField(e.target.checked)}
              />
              视野 1..N
            </label>
            <button
              disabled={busy}
              onClick={applyBulk}
              className="px-3.5 h-8 rounded-lg text-[12px] font-medium text-white disabled:opacity-50"
              style={{ background: 'var(--accent)' }}
            >
              批量应用
            </button>
            <button
              onClick={() => setSelectedIds([])}
              className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)]"
              style={{ color: 'var(--text-muted)' }}
              title="取消勾选"
              aria-label="取消批量勾选"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
