import React from 'react'
import {
  ScanSearch,
  Database,
  SlidersHorizontal,
  BarChart3,
  Command,
  Keyboard,
  Sun,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Microscope,
} from 'lucide-react'
import type { DrawerType, NavTab, Theme } from '../types'

interface SidebarProps {
  activeTab: NavTab
  onSelectTab: (tab: NavTab) => void
  collapsed: boolean
  onToggleCollapse: () => void
  theme: Theme
  onToggleTheme: () => void
  onOpenCommand: () => void
  onOpenDrawer: (drawer: DrawerType) => void
  missingCount: number
  methodConfirmed: boolean
  isRunning: boolean
  reviewedCount: number
  totalCount: number
}

export const Sidebar: React.FC<SidebarProps> = ({
  activeTab,
  onSelectTab,
  collapsed,
  onToggleCollapse,
  theme,
  onToggleTheme,
  onOpenCommand,
  onOpenDrawer,
  missingCount,
  methodConfirmed,
  isRunning,
  reviewedCount,
  totalCount,
}) => {
  const navItems: {
    id: NavTab
    label: string
    sub: string
    icon: React.ReactNode
    badge?: number
    dot?: 'ok' | 'warn' | 'running'
  }[] = [
    {
      id: 'select',
      label: '选区工作台',
      sub: '逐视野 ROI 标注',
      icon: <ScanSearch className="w-[17px] h-[17px]" />,
    },
    {
      id: 'data',
      label: '数据治理',
      sub: '目录与样本核对',
      icon: <Database className="w-[17px] h-[17px]" />,
      badge: missingCount > 0 ? missingCount : undefined,
    },
    {
      id: 'method',
      label: '分析方案',
      sub: '三通道串联掩膜',
      icon: <SlidersHorizontal className="w-[17px] h-[17px]" />,
      dot: methodConfirmed ? 'ok' : 'warn',
    },
    {
      id: 'analysis',
      label: '统计指挥台',
      sub: 'Imaris 批处理与交付',
      icon: <BarChart3 className="w-[17px] h-[17px]" />,
      dot: isRunning ? 'running' : undefined,
    },
  ]

  const pct = totalCount > 0 ? Math.round((reviewedCount / totalCount) * 100) : 0

  return (
    <aside
      className="flex flex-col shrink-0 select-none transition-all duration-200 border-r"
      style={{
        width: collapsed ? 62 : 216,
        background: 'var(--bg-surface)',
        borderColor: 'var(--border-hairline)',
      }}
    >
      {/* Brand header */}
      <div
        className="h-12 px-3 flex items-center justify-between border-b"
        style={{ borderColor: 'var(--border-hairline)' }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="w-7 h-7 rounded-lg flex items-center justify-center shrink-0 text-white"
            style={{
              background: 'linear-gradient(135deg, #4f46e5 0%, #7c3aed 100%)',
              boxShadow: '0 2px 8px rgba(79,70,229,0.32)',
            }}
          >
            <Microscope className="w-4 h-4" />
          </div>
          {!collapsed && (
            <div className="truncate">
              <div className="text-[13px] font-semibold tracking-tight leading-none">MOAB2 Studio</div>
              <div className="text-[10px] mt-1 font-mono-num" style={{ color: 'var(--text-muted)' }}>
                PORTABLE v{typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '0.4.1'}
              </div>
            </div>
          )}
        </div>
        {!collapsed && (
          <button
            onClick={onToggleCollapse}
            title="收起导航栏"
            aria-label="收起导航栏"
            className="p-1 rounded-md transition-colors hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-muted)' }}
          >
            <PanelLeftClose className="w-4 h-4" />
          </button>
        )}
      </div>

      {/* Quick Command Trigger */}
      <div className="px-2.5 pt-3 pb-2">
        <button
          onClick={onOpenCommand}
          title="全局命令面板 (Ctrl+K)"
          aria-label="打开全局命令面板 (Ctrl+K)"
          className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border text-[12px] transition-colors hover:bg-[var(--bg-hover)]"
          style={{
            background: 'var(--bg-subtle)',
            borderColor: 'var(--border-hairline)',
            color: 'var(--text-secondary)',
          }}
        >
          <span className="flex items-center gap-2 truncate">
            <Command className="w-3.5 h-3.5 shrink-0" />
            {!collapsed && <span>快速命令…</span>}
          </span>
          {!collapsed && (
            <kbd
              className="px-1.5 py-0.5 text-[10px] rounded font-mono-num border"
              style={{
                background: 'var(--bg-surface)',
                borderColor: 'var(--border-hairline)',
                color: 'var(--text-muted)',
              }}
            >
              Ctrl K
            </kbd>
          )}
        </button>
      </div>

      {/* Main Navigation */}
      <nav className="flex-1 px-2 py-1 space-y-0.5 overflow-y-auto">
        {!collapsed && (
          <div
            className="px-2 pt-2 pb-1.5 text-[10px] font-medium uppercase tracking-wider"
            style={{ color: 'var(--text-muted)' }}
          >
            工作区
          </div>
        )}
        {navItems.map((item) => {
          const active = activeTab === item.id
          return (
            <button
              key={item.id}
              onClick={() => onSelectTab(item.id)}
              title={collapsed ? item.label : undefined}
              aria-label={item.label}
              aria-current={active ? 'page' : undefined}
              className="w-full relative flex items-center gap-2.5 px-2.5 py-2 rounded-lg text-left transition-all"
              style={{
                background: active ? 'var(--accent-soft)' : 'transparent',
                color: active ? 'var(--accent-text)' : 'var(--text-secondary)',
                fontWeight: active ? 600 : 500,
              }}
            >
              <span className="shrink-0">{item.icon}</span>
              {!collapsed && (
                <div className="flex-1 min-w-0">
                  <div className="text-[13px] leading-tight truncate">{item.label}</div>
                </div>
              )}
              {!collapsed && item.badge !== undefined && (
                <span
                  className="px-1.5 py-0.5 text-[10px] font-mono-num rounded-full font-semibold"
                  style={{ background: 'var(--danger-soft)', color: 'var(--danger)' }}
                >
                  {item.badge}
                </span>
              )}
              {!collapsed && item.dot && (
                <span
                  className={`w-2 h-2 rounded-full shrink-0 ${item.dot === 'running' ? 'animate-pulse' : ''}`}
                  style={{
                    background:
                      item.dot === 'ok'
                        ? 'var(--ok)'
                        : item.dot === 'warn'
                        ? 'var(--warn)'
                        : '#6366f1',
                  }}
                />
              )}
              {collapsed && (item.badge !== undefined || item.dot) && (
                <span
                  className="absolute top-1.5 right-1.5 w-2 h-2 rounded-full"
                  style={{
                    background:
                      item.badge !== undefined
                        ? 'var(--danger)'
                        : item.dot === 'ok'
                        ? 'var(--ok)'
                        : item.dot === 'warn'
                        ? 'var(--warn)'
                        : '#6366f1',
                  }}
                />
              )}
            </button>
          )
        })}
      </nav>

      {/* Review Progress Card */}
      {!collapsed && (
        <div className="px-3 pb-3">
          <div
            className="p-2.5 rounded-lg border"
            style={{
              background: 'var(--bg-subtle)',
              borderColor: 'var(--border-hairline)',
            }}
          >
            <div className="flex items-center justify-between text-[11px] mb-1.5">
              <span style={{ color: 'var(--text-secondary)' }}>审阅进度</span>
              <span className="font-mono-num font-semibold" style={{ color: 'var(--text-primary)' }}>
                {reviewedCount}/{totalCount} ({pct}%)
              </span>
            </div>
            <div
              className="h-1.5 rounded-full overflow-hidden"
              style={{ background: 'var(--border-hairline)' }}
            >
              <div
                className="h-full rounded-full transition-all duration-300"
                style={{ width: `${pct}%`, background: 'var(--accent)' }}
              />
            </div>
          </div>
        </div>
      )}

      {/* Bottom utility buttons */}
      <div
        className="p-2 border-t flex flex-col gap-0.5"
        style={{ borderColor: 'var(--border-hairline)' }}
      >
        {collapsed && (
          <button
            onClick={onToggleCollapse}
            title="展开导航栏"
            aria-label="展开导航栏"
            className="w-full flex items-center justify-center py-2 rounded-lg transition-colors hover:bg-[var(--bg-hover)]"
            style={{ color: 'var(--text-secondary)' }}
          >
            <PanelLeftOpen className="w-4 h-4" />
          </button>
        )}
        <button
          onClick={() => onOpenDrawer('shortcuts')}
          title="快捷键说明 (?)"
          aria-label="快捷键说明 (?)"
          className="w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded-lg text-[12px] transition-colors hover:bg-[var(--bg-hover)]"
          style={{ color: 'var(--text-secondary)' }}
        >
          <Keyboard className="w-4 h-4 shrink-0" />
          {!collapsed && <span>快捷键</span>}
        </button>
        <button
          onClick={onToggleTheme}
          title="切换明暗主题"
          aria-label={theme === 'light' ? '切换至暗房深色模式' : '切换至清爽浅色模式'}
          className="w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded-lg text-[12px] transition-colors hover:bg-[var(--bg-hover)]"
          style={{ color: 'var(--text-secondary)' }}
        >
          {theme === 'light' ? (
            <Moon className="w-4 h-4 shrink-0" />
          ) : (
            <Sun className="w-4 h-4 shrink-0" />
          )}
          {!collapsed && <span>{theme === 'light' ? '暗房深色模式' : '清爽浅色模式'}</span>}
        </button>
      </div>
    </aside>
  )
}
