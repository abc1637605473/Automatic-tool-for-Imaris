import React, { useEffect, useMemo, useRef, useState } from 'react'
import {
  Search,
  ScanSearch,
  Database,
  SlidersHorizontal,
  BarChart3,
  Sun,
  Moon,
  FolderPlus,
  Play,
  FileSpreadsheet,
  Crosshair,
  ShieldCheck,
  Trash2,
} from 'lucide-react'
import type { BackendField, DrawerType, NavTab, Theme } from '../types'

interface CommandPaletteProps {
  open: boolean
  onClose: () => void
  fields: BackendField[]
  theme: Theme
  onToggleTheme: () => void
  onSelectTab: (tab: NavTab) => void
  onSelectField: (fieldId: string) => void
  onOpenDrawer: (drawer: DrawerType) => void
  onOpenDirectories: () => void
  onOpenCalibration: () => void
  onStartBatch: () => void
}

interface CmdItem {
  id: string
  group: string
  label: string
  hint?: string
  icon: React.ReactNode
  action: () => void
}

export const CommandPalette: React.FC<CommandPaletteProps> = ({
  open,
  onClose,
  fields,
  theme,
  onToggleTheme,
  onSelectTab,
  onSelectField,
  onOpenDrawer,
  onOpenDirectories,
  onOpenCalibration,
  onStartBatch,
}) => {
  const [query, setQuery] = useState('')
  const [idx, setIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (open) {
      setQuery('')
      setIdx(0)
      setTimeout(() => inputRef.current?.focus(), 20)
    }
  }, [open])

  const commands = useMemo<CmdItem[]>(() => {
    const base: CmdItem[] = [
      {
        id: 'nav-select',
        group: '工作区跳转',
        label: '前往：选区工作台',
        hint: 'Canvas',
        icon: <ScanSearch className="w-4 h-4" />,
        action: () => onSelectTab('select'),
      },
      {
        id: 'nav-data',
        group: '工作区跳转',
        label: '前往：数据治理与样本核对',
        hint: 'Data',
        icon: <Database className="w-4 h-4" />,
        action: () => onSelectTab('data'),
      },
      {
        id: 'nav-method',
        group: '工作区跳转',
        label: '前往：三通道串联分析方案',
        hint: 'Method',
        icon: <SlidersHorizontal className="w-4 h-4" />,
        action: () => onSelectTab('method'),
      },
      {
        id: 'nav-analysis',
        group: '工作区跳转',
        label: '前往：Imaris 统计指挥台',
        hint: 'Analysis',
        icon: <BarChart3 className="w-4 h-4" />,
        action: () => onSelectTab('analysis'),
      },
      {
        id: 'act-dir',
        group: '快捷操作',
        label: '添加数据目录 / 载入 OIB·ND2·IMS 文件',
        icon: <FolderPlus className="w-4 h-4" />,
        action: onOpenDirectories,
      },
      {
        id: 'act-reset',
        group: '快捷操作',
        label: '清空工具内部记录 / 目录缓存 / 选区',
        hint: '只读原图不受影响',
        icon: <Trash2 className="w-4 h-4 text-rose-500" />,
        action: () => onOpenDrawer('reset'),
      },
      {
        id: 'act-run',
        group: '快捷操作',
        label: '启动 / 继续 Imaris 批量统计',
        icon: <Play className="w-4 h-4" />,
        action: () => {
          onSelectTab('analysis')
          onStartBatch()
        },
      },
      {
        id: 'act-cal',
        group: '快捷操作',
        label: '启动 Imaris Edit / Unify 按钮校准向导',
        icon: <Crosshair className="w-4 h-4" />,
        action: onOpenCalibration,
      },
      {
        id: 'act-res',
        group: '快捷操作',
        label: '配置磁盘与内存安全限额',
        icon: <ShieldCheck className="w-4 h-4" />,
        action: () => onOpenDrawer('resources'),
      },
      {
        id: 'act-exp',
        group: '快捷操作',
        label: '打开选区交接清单 / 快照导出',
        icon: <FileSpreadsheet className="w-4 h-4" />,
        action: () => onOpenDrawer('export'),
      },
      {
        id: 'act-theme',
        group: '界面外观',
        label: theme === 'light' ? '切换为暗房深色模式' : '切换为清爽浅色模式',
        icon: theme === 'light' ? <Moon className="w-4 h-4" /> : <Sun className="w-4 h-4" />,
        action: onToggleTheme,
      },
    ]

    const fieldCmds: CmdItem[] = fields.map((f) => ({
      id: `field-${f.id}`,
      group: '快速跳转视野',
      label: f.name,
      hint: `${f.sample.group || '未分组'} · ${f.rois.length} ROI`,
      icon: <ScanSearch className="w-3.5 h-3.5 opacity-70" />,
      action: () => {
        onSelectField(f.id)
        onSelectTab('select')
      },
    }))

    return [...base, ...fieldCmds]
  }, [fields, theme, onOpenCalibration, onOpenDirectories, onOpenDrawer, onSelectField, onSelectTab, onStartBatch, onToggleTheme])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return commands.slice(0, 15)
    return commands.filter(
      (c) =>
        c.label.toLowerCase().includes(q) ||
        (c.hint && c.hint.toLowerCase().includes(q)) ||
        c.group.toLowerCase().includes(q)
    )
  }, [commands, query])

  useEffect(() => {
    setIdx(0)
  }, [query])

  if (!open) return null

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setIdx((i) => (i + 1) % Math.max(1, filtered.length))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setIdx((i) => (i - 1 + filtered.length) % Math.max(1, filtered.length))
    } else if (e.key === 'Enter' && filtered[idx]) {
      e.preventDefault()
      filtered[idx].action()
      onClose()
    } else if (e.key === 'Escape') {
      e.preventDefault()
      onClose()
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="全局命令面板"
      className="fixed inset-0 z-50 flex items-start justify-center pt-[14vh] px-4"
      style={{ background: 'rgba(6, 9, 15, 0.45)', backdropFilter: 'blur(4px)' }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        className="w-full max-w-[540px] rounded-xl border overflow-hidden"
        style={{
          background: 'var(--bg-surface)',
          borderColor: 'var(--border-strong)',
          boxShadow: 'var(--shadow-float)',
        }}
        onKeyDown={handleKeyDown}
      >
        <div
          className="flex items-center gap-2.5 px-3.5 h-12 border-b"
          style={{ borderColor: 'var(--border-hairline)' }}
        >
          <Search className="w-4 h-4 shrink-0" style={{ color: 'var(--text-muted)' }} />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索命令、视野文件名、清理缓存或校准…"
            className="flex-1 bg-transparent outline-none text-[13.5px]"
            style={{ color: 'var(--text-primary)' }}
          />
          <kbd
            className="px-1.5 py-0.5 text-[10px] rounded border font-mono-num"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: 'var(--border-hairline)',
              color: 'var(--text-muted)',
            }}
          >
            ESC
          </kbd>
        </div>

        <div className="max-h-[340px] overflow-y-auto p-1.5">
          {filtered.length === 0 ? (
            <div className="py-10 text-center text-[12.5px]" style={{ color: 'var(--text-muted)' }}>
              没有匹配的命令或视野
            </div>
          ) : (
            filtered.map((item, i) => {
              const prevGroup = i > 0 ? filtered[i - 1].group : null
              const active = i === idx
              return (
                <React.Fragment key={item.id}>
                  {item.group !== prevGroup && (
                    <div
                      className="px-2.5 pt-2 pb-1 text-[10px] font-medium uppercase tracking-wider"
                      style={{ color: 'var(--text-muted)' }}
                    >
                      {item.group}
                    </div>
                  )}
                  <button
                    onMouseEnter={() => setIdx(i)}
                    onClick={() => {
                      item.action()
                      onClose()
                    }}
                    className="w-full flex items-center justify-between gap-3 px-2.5 py-2 rounded-lg text-left text-[13px] transition-colors"
                    style={{
                      background: active ? 'var(--accent-soft)' : 'transparent',
                      color: active ? 'var(--accent-text)' : 'var(--text-primary)',
                    }}
                  >
                    <span className="flex items-center gap-2.5 truncate">
                      <span className="shrink-0 opacity-80">{item.icon}</span>
                      <span className="truncate">{item.label}</span>
                    </span>
                    {item.hint && (
                      <span className="text-[11px] font-mono-num shrink-0" style={{ color: 'var(--text-muted)' }}>
                        {item.hint}
                      </span>
                    )}
                  </button>
                </React.Fragment>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
