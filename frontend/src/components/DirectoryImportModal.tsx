import React, { useEffect, useState } from 'react'
import {
  X,
  FolderOpen,
  FolderPlus,
  FilePlus2,
  FolderTree,
  Tag,
  FileText,
  Check,
  RefreshCw,
  Trash2,
  Layers,
  Loader2,
} from 'lucide-react'
import type { BackendDirectory, DirectoryGroupMode, ImageFormat } from '../types'
import { api } from '../api/client'

interface DirectoryImportModalProps {
  open: boolean
  onClose: () => void
  directories: BackendDirectory[]
  groups: string[]
  onSaveAndScanDirectory: (payload: {
    path: string
    group_mode: DirectoryGroupMode
    group: string
    recursive: boolean
    formats: string[]
  }) => Promise<void>
  onScanDirectory: (id: string) => Promise<void>
  onRemoveDirectory: (id: string) => Promise<void>
  onImportPaths: (paths: string[]) => Promise<void>
  onToast: (msg: string) => void
  onError: (err: unknown) => void
}

const ALL_FORMATS: ImageFormat[] = ['OIB', 'ND2', 'IMS']

export const DirectoryImportModal: React.FC<DirectoryImportModalProps> = ({
  open,
  onClose,
  directories,
  groups,
  onSaveAndScanDirectory,
  onScanDirectory,
  onRemoveDirectory,
  onImportPaths,
  onToast,
  onError,
}) => {
  const [tab, setTab] = useState<'folder' | 'files'>('folder')

  // Tab 1: Folder Mode
  const [dirPath, setDirPath] = useState('')
  const [groupMode, setGroupMode] = useState<'subfolder' | 'fixed' | 'filename'>('subfolder')
  const [fixedGroup, setFixedGroup] = useState(groups[0] || '')
  const [recursive, setRecursive] = useState(true)
  const [formats, setFormats] = useState<ImageFormat[]>(['OIB', 'ND2', 'IMS'])
  const [pickingFolder, setPickingFolder] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  // Tab 2: Direct Multi-File Picker
  const [fileFormatsFilter, setFileFormatsFilter] = useState<ImageFormat[]>(['OIB', 'ND2', 'IMS'])
  const [pickedPaths, setPickedPaths] = useState<string[]>([])
  const [pastePaths, setPastePaths] = useState('')
  const [pickingFiles, setPickingFiles] = useState(false)

  useEffect(() => {
    if (groups.length > 0 && !groups.includes(fixedGroup)) {
      setFixedGroup(groups[0])
    }
  }, [groups, fixedGroup])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitting) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, submitting, onClose])

  if (!open) return null

  const toggleFormat = (fmt: ImageFormat) => {
    setFormats((prev) =>
      prev.includes(fmt) ? (prev.length > 1 ? prev.filter((x) => x !== fmt) : prev) : [...prev, fmt]
    )
  }

  const toggleFileFilterFormat = (fmt: ImageFormat) => {
    setFileFormatsFilter((prev) =>
      prev.includes(fmt) ? (prev.length > 1 ? prev.filter((x) => x !== fmt) : prev) : [...prev, fmt]
    )
  }

  const handleBrowseFolder = async () => {
    setPickingFolder(true)
    try {
      const r = await api.pickDirectory()
      if (!r.cancelled && r.path) {
        setDirPath(r.path)
        onToast(`已选择本机目录：${r.path}`)
      }
    } catch (e) {
      onError(e)
    } finally {
      setPickingFolder(false)
    }
  }

  const handleConfirmFolder = async () => {
    if (!dirPath.trim()) {
      onToast('请先点击「浏览本机文件夹」选择一个目录')
      return
    }
    if (groupMode === 'fixed' && !fixedGroup) {
      onToast('请选择该目录对应的实验组（如列表为空，请先在数据页建立实验组，或选择“按子文件夹自动分组”）')
      return
    }
    setSubmitting(true)
    try {
      await onSaveAndScanDirectory({
        path: dirPath.trim(),
        group_mode: groupMode === 'subfolder' ? 'subfolder' : 'manual',
        group: groupMode === 'fixed' ? fixedGroup : '',
        recursive: groupMode === 'subfolder' ? true : recursive,
        formats: formats.map((f) => '.' + f.toLowerCase()),
      })
      setDirPath('')
      onClose()
    } catch (e) {
      onError(e)
    } finally {
      setSubmitting(false)
    }
  }

  const handleBrowseFiles = async () => {
    setPickingFiles(true)
    try {
      const r = await api.pickFiles(fileFormatsFilter.map((f) => '.' + f.toLowerCase()))
      if (!r.cancelled && r.paths?.length) {
        setPickedPaths((prev) => {
          const seen = new Set(prev)
          return [...prev, ...r.paths!.filter((p) => !seen.has(p))]
        })
        onToast(`已选取 ${r.paths.length} 个图像文件`)
      }
    } catch (e) {
      onError(e)
    } finally {
      setPickingFiles(false)
    }
  }

  const handleConfirmFiles = async () => {
    const pasted = pastePaths
      .split(/\r?\n/)
      .map((s) => s.trim().replace(/^"|"$/g, ''))
      .filter(Boolean)
    const combined = Array.from(new Set([...pickedPaths, ...pasted]))
    if (combined.length === 0) {
      onToast('请点击「打开文件选择窗」勾选 OIB / ND2 / IMS 文件，或在下方粘贴路径')
      return
    }
    setSubmitting(true)
    try {
      await onImportPaths(combined)
      setPickedPaths([])
      setPastePaths('')
      onClose()
    } catch (e) {
      onError(e)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="添加数据目录与图像文件"
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'rgba(6, 9, 15, 0.56)', backdropFilter: 'blur(4px)' }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !submitting) onClose()
      }}
    >
      <div
        className="w-full max-w-[780px] rounded-2xl border overflow-hidden flex flex-col max-h-[88vh]"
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
              <FolderPlus className="w-4 h-4" />
            </div>
            <div>
              <div className="text-[10.5px] font-semibold uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
                原始图像全程只读 · 扫描仅读元数据不移动原图
              </div>
              <h3 className="text-[15px] font-semibold">添加数据目录与图像文件</h3>
            </div>
          </div>
          <button
            disabled={submitting}
            onClick={onClose}
            aria-label="关闭添加数据弹窗"
            title="关闭 (Esc)"
            className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-muted)' }}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Mode Switch Tabs */}
        <div
          className="px-5 pt-2.5 flex items-center gap-2 border-b text-[12.5px]"
          style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
        >
          <button
            onClick={() => setTab('folder')}
            className="relative px-3.5 py-2 font-semibold flex items-center gap-1.5 transition-colors"
            style={{ color: tab === 'folder' ? 'var(--accent-text)' : 'var(--text-secondary)' }}
          >
            <FolderOpen className="w-4 h-4" />
            按文件夹批量扫描
            {tab === 'folder' && (
              <span className="absolute bottom-0 left-2 right-2 h-0.5 rounded-full" style={{ background: 'var(--accent)' }} />
            )}
          </button>
          <button
            onClick={() => setTab('files')}
            className="relative px-3.5 py-2 font-semibold flex items-center gap-1.5 transition-colors"
            style={{ color: tab === 'files' ? 'var(--accent-text)' : 'var(--text-secondary)' }}
          >
            <FilePlus2 className="w-4 h-4" />
            直接选择 OIB / ND2 / IMS 文件载入
            {tab === 'files' && (
              <span className="absolute bottom-0 left-2 right-2 h-0.5 rounded-full" style={{ background: 'var(--accent)' }} />
            )}
          </button>
        </div>

        {/* Modal Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5 text-[12.5px]">
          {tab === 'folder' ? (
            <>
              {/* Step 1: Native Windows Folder Picker */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-semibold">① 选择本机原始图像目录</span>
                  <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                    调用本机系统目录选择弹窗
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={pickingFolder || submitting}
                    onClick={handleBrowseFolder}
                    className="flex items-center gap-1.5 px-4 h-9 rounded-lg text-[12.5px] font-semibold text-white shrink-0 hover:opacity-90 disabled:opacity-60"
                    style={{ background: 'var(--accent)' }}
                  >
                    {pickingFolder ? <Loader2 className="w-4 h-4 animate-spin" /> : <FolderOpen className="w-4 h-4" />}
                    {pickingFolder ? '等待系统目录窗…' : '浏览本机文件夹…'}
                  </button>
                  <input
                    value={dirPath}
                    onChange={(e) => setDirPath(e.target.value)}
                    placeholder="点击左侧按钮选择电脑目录（也可粘贴完整文件夹路径）"
                    className="flex-1 h-9 px-3 rounded-lg border font-mono-num text-[12px] outline-none"
                    style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                  />
                </div>
              </div>

              {/* Step 2: Folder / Subfolder Grouping Strategy */}
              <div className="space-y-2">
                <span className="font-semibold">② 文件夹 / 子文件夹分组方式</span>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
                  {[
                    {
                      id: 'subfolder' as const,
                      icon: <FolderTree className="w-4 h-4 text-indigo-500" />,
                      title: '按子文件夹自动分组',
                      desc: '一级子文件夹名 → 实验组，二级子文件夹名 → 鼠号（自动递归）',
                    },
                    {
                      id: 'fixed' as const,
                      icon: <Tag className="w-4 h-4 text-emerald-500" />,
                      title: '整目录指定同一实验组',
                      desc: '该文件夹下所有图像统一归入下方选定的实验组',
                    },
                    {
                      id: 'filename' as const,
                      icon: <FileText className="w-4 h-4 text-amber-500" />,
                      title: '按文件名规则识别',
                      desc: '按数据页保存的分隔符与段数从文件名自动解析组别与鼠号',
                    },
                  ].map((opt) => {
                    const active = groupMode === opt.id
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => {
                          setGroupMode(opt.id)
                          if (opt.id === 'subfolder') setRecursive(true)
                        }}
                        className="p-3 rounded-xl border text-left transition-all space-y-1"
                        style={{
                          background: active ? 'var(--accent-soft)' : 'var(--bg-subtle)',
                          borderColor: active ? 'var(--accent)' : 'var(--border-hairline)',
                        }}
                      >
                        <div className="flex items-center justify-between">
                          <span className="flex items-center gap-1.5 font-semibold text-[12px]">
                            {opt.icon}
                            {opt.title}
                          </span>
                          {active && <Check className="w-3.5 h-3.5 text-indigo-500" />}
                        </div>
                        <p className="text-[11px] leading-relaxed" style={{ color: 'var(--text-muted)' }}>
                          {opt.desc}
                        </p>
                      </button>
                    )
                  })}
                </div>

                {groupMode === 'fixed' && (
                  <div className="flex items-center gap-2 pt-1">
                    <span className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                      目录所属实验组：
                    </span>
                    {groups.length > 0 ? (
                      <select
                        value={fixedGroup}
                        onChange={(e) => setFixedGroup(e.target.value)}
                        className="h-8 px-3 rounded-lg border text-[12px] outline-none min-w-[160px]"
                        style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                      >
                        {groups.map((g) => (
                          <option key={g} value={g}>
                            {g}
                          </option>
                        ))}
                      </select>
                    ) : (
                      <span className="text-[11.5px]" style={{ color: 'var(--warn)' }}>
                        当前尚未登记实验组，请先在「数据治理 → 实验组与命名规则」中添加，或选择“按子文件夹自动分组”自动建立
                      </span>
                    )}
                  </div>
                )}
              </div>

              {/* Step 3: File Formats (OIB / ND2 / IMS) & Recursive Toggle */}
              <div
                className="p-3.5 rounded-xl border flex flex-wrap items-center justify-between gap-3"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="flex flex-wrap items-center gap-3">
                  <span className="font-semibold text-[12px]">③ 载入格式筛选：</span>
                  {ALL_FORMATS.map((fmt) => {
                    const on = formats.includes(fmt)
                    return (
                      <label
                        key={fmt}
                        className="flex items-center gap-1.5 px-2.5 h-7 rounded-lg border text-[12px] font-mono-num font-semibold cursor-pointer transition-colors"
                        style={{
                          background: on ? 'var(--accent-soft)' : 'var(--bg-surface)',
                          borderColor: on ? 'var(--accent)' : 'var(--border-hairline)',
                          color: on ? 'var(--accent-text)' : 'var(--text-muted)',
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={() => toggleFormat(fmt)}
                          className="accent-indigo-600"
                        />
                        {fmt}
                      </label>
                    )
                  })}
                </div>

                <label className="flex items-center gap-1.5 text-[12px] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={groupMode === 'subfolder' ? true : recursive}
                    disabled={groupMode === 'subfolder'}
                    onChange={(e) => setRecursive(e.target.checked)}
                  />
                  <span>包含子文件夹</span>
                </label>
              </div>

              <div className="flex justify-end">
                <button
                  disabled={submitting}
                  onClick={handleConfirmFolder}
                  className="flex items-center gap-1.5 px-5 h-9 rounded-lg text-[12.5px] font-semibold text-white hover:opacity-90 disabled:opacity-60"
                  style={{ background: 'var(--accent)' }}
                >
                  {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <FolderPlus className="w-4 h-4" />}
                  保存目录并增量扫描
                </button>
              </div>

              {/* Saved Directories List */}
              <div className="pt-3 border-t space-y-2" style={{ borderColor: 'var(--border-hairline)' }}>
                <div className="text-[11.5px] font-semibold" style={{ color: 'var(--text-muted)' }}>
                  已保存的数据目录 ({directories.length})
                </div>
                {directories.length === 0 ? (
                  <div className="py-5 text-center text-[12px]" style={{ color: 'var(--text-muted)' }}>
                    暂无已保存目录
                  </div>
                ) : (
                  <div className="space-y-2">
                    {directories.map((d) => (
                      <div
                        key={d.id}
                        className="p-3 rounded-xl border flex items-center justify-between gap-3"
                        style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                      >
                        <div className="min-w-0">
                          <div className="font-mono-num text-[11.5px] font-medium truncate" title={d.path}>
                            {d.path}
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 mt-1 text-[10.5px]">
                            <span
                              className="px-1.5 py-0.5 rounded font-medium"
                              style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                            >
                              {d.group_mode === 'subfolder'
                                ? '按子文件夹自动分组'
                                : d.group
                                ? `整目录组：${d.group}`
                                : '按文件名识别'}
                            </span>
                            <span className="px-1.5 py-0.5 rounded font-mono-num" style={{ background: 'var(--bg-surface)' }}>
                              {d.formats.map((x) => x.replace('.', '').toUpperCase()).join(' / ')}
                            </span>
                            <span style={{ color: 'var(--text-muted)' }}>
                              {d.recursive ? '含子目录' : '仅当前层'}
                              {d.last_scan ? ` · 发现 ${d.last_scan.found} / 新增 ${d.last_scan.added}` : ''}
                            </span>
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <button
                            disabled={submitting}
                            onClick={async () => {
                              setSubmitting(true)
                              try {
                                await onScanDirectory(d.id)
                                onClose()
                              } catch (e) {
                                onError(e)
                              } finally {
                                setSubmitting(false)
                              }
                            }}
                            className="p-1.5 rounded-lg border hover:bg-[var(--bg-hover)]"
                            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
                            title="增量重扫该目录"
                            aria-label={`增量重扫目录 ${d.path}`}
                          >
                            <RefreshCw className="w-3.5 h-3.5" />
                          </button>
                          <button
                            disabled={submitting}
                            onClick={async () => {
                              setSubmitting(true)
                              try {
                                await onRemoveDirectory(d.id)
                              } catch (e) {
                                onError(e)
                              } finally {
                                setSubmitting(false)
                              }
                            }}
                            className="p-1.5 rounded-lg border hover:bg-[var(--danger-soft)]"
                            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)', color: 'var(--danger)' }}
                            title="移除目录记录（不删磁盘原图）"
                            aria-label={`移除目录 ${d.path}`}
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          ) : (
            /* ================= Tab 2: Direct OIB / ND2 / IMS File Picker ================= */
            <div className="space-y-4">
              <div
                className="p-3.5 rounded-xl border flex flex-wrap items-center justify-between gap-3"
                style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
              >
                <div className="flex flex-wrap items-center gap-2.5">
                  <span className="font-semibold text-[12px]">弹窗筛选格式：</span>
                  {ALL_FORMATS.map((fmt) => {
                    const on = fileFormatsFilter.includes(fmt)
                    return (
                      <label
                        key={fmt}
                        className="flex items-center gap-1.5 px-2.5 h-7 rounded-lg border text-[12px] font-mono-num font-semibold cursor-pointer"
                        style={{
                          background: on ? 'var(--accent-soft)' : 'var(--bg-surface)',
                          borderColor: on ? 'var(--accent)' : 'var(--border-hairline)',
                          color: on ? 'var(--accent-text)' : 'var(--text-muted)',
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={() => toggleFileFilterFormat(fmt)}
                          className="accent-indigo-600"
                        />
                        .{fmt.toLowerCase()}
                      </label>
                    )
                  })}
                </div>
                <span className="text-[11px]" style={{ color: 'var(--text-muted)' }}>
                  支持跨目录多选后一并登记
                </span>
              </div>

              {/* Native Windows Multi-File Picker Trigger */}
              <button
                type="button"
                disabled={pickingFiles || submitting}
                onClick={handleBrowseFiles}
                className="w-full p-6 rounded-xl border-2 border-dashed text-center space-y-2 cursor-pointer transition-colors hover:bg-[var(--bg-subtle)] disabled:opacity-60"
                style={{ borderColor: 'var(--border-strong)' }}
              >
                <div
                  className="w-10 h-10 rounded-xl mx-auto flex items-center justify-center"
                  style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
                >
                  {pickingFiles ? <Loader2 className="w-5 h-5 animate-spin" /> : <FilePlus2 className="w-5 h-5" />}
                </div>
                <div className="font-semibold text-[13.5px]">
                  {pickingFiles ? '正在等待系统文件选择窗…' : '点击打开本机文件选择窗（可多选 OIB / ND2 / IMS）'}
                </div>
                <div className="text-[11.5px] font-mono-num" style={{ color: 'var(--text-muted)' }}>
                  当前筛选：{fileFormatsFilter.map((f) => `*.${f.toLowerCase()}`).join('  /  ')}
                </div>
              </button>

              {pickedPaths.length > 0 && (
                <div
                  className="p-3 rounded-xl border space-y-2"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                >
                  <div className="flex items-center justify-between text-[12px]">
                    <span className="font-semibold">已选待载入文件 ({pickedPaths.length})</span>
                    <button
                      onClick={() => setPickedPaths([])}
                      className="text-[11px] hover:underline"
                      style={{ color: 'var(--danger)' }}
                    >
                      清空已选
                    </button>
                  </div>
                  <div className="max-h-32 overflow-y-auto space-y-1 font-mono-num text-[11px]">
                    {pickedPaths.map((p) => (
                      <div key={p} className="flex items-center justify-between gap-2 py-0.5">
                        <span className="truncate" title={p}>
                          {p}
                        </span>
                        <button
                          onClick={() => setPickedPaths((prev) => prev.filter((x) => x !== p))}
                          className="text-rose-400 hover:underline shrink-0"
                        >
                          移除
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <label className="block space-y-1.5">
                <span className="flex items-center gap-1.5 font-medium text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                  <Layers className="w-3.5 h-3.5" />
                  或粘贴完整文件 / 目录路径（可选，每行一条）
                </span>
                <textarea
                  rows={3}
                  value={pastePaths}
                  onChange={(e) => setPastePaths(e.target.value)}
                  placeholder={'D:\\实验数据\\Ctrl-M01-S1-01.oib\nD:\\实验数据\\Exp-M02-S1-01.nd2'}
                  className="w-full p-2.5 rounded-lg border font-mono-num text-[11.5px] outline-none"
                  style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
                />
              </label>

              <div className="flex justify-end">
                <button
                  disabled={submitting}
                  onClick={handleConfirmFiles}
                  className="flex items-center gap-1.5 px-5 h-9 rounded-lg text-[12.5px] font-semibold text-white hover:opacity-90 disabled:opacity-60"
                  style={{ background: 'var(--accent)' }}
                >
                  {submitting ? <Loader2 className="w-4 h-4 animate-spin" /> : <FilePlus2 className="w-4 h-4" />}
                  读取原图信息并载入
                </button>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
