import React, { useState } from 'react'
import {
  Terminal,
  ChevronUp,
  ChevronDown,
  Play,
  Square,
  Cpu,
  HardDrive,
  ShieldCheck,
} from 'lucide-react'
import type {
  BackendAnalysisStatus,
  BackendEnvironmentStatus,
  BackendResourcePolicy,
  BackendResourceSample,
  EffectiveFieldStatus,
  LogEntry,
} from '../types'
import { STATUS_META } from '../constants/statusMeta'

interface BottomTelemetryDrawerProps {
  logs: LogEntry[]
  analysis: BackendAnalysisStatus | null
  imarisEnv: BackendEnvironmentStatus | null
  resourceSample: BackendResourceSample | null
  resourcePolicy: BackendResourcePolicy | null
  onStartBatch: () => void
  onStopBatch: () => void
}

const fmt = (n?: number, d = 1) => (typeof n === 'number' && Number.isFinite(n) ? n.toFixed(d) : '—')

export const BottomTelemetryDrawer: React.FC<BottomTelemetryDrawerProps> = ({
  logs,
  analysis,
  imarisEnv,
  resourceSample,
  resourcePolicy,
  onStartBatch,
  onStopBatch,
}) => {
  const [expanded, setExpanded] = useState(false)
  const [tab, setTab] = useState<'logs' | 'queue'>('logs')

  const isRunning = !!analysis?.running
  const queueRows = analysis?.batch?.fields || analysis?.field_states || []
  const doneCount = queueRows.filter((f) => f.status === 'complete').length

  const imarisRam = resourceSample?.imaris_ram_gb ?? 0
  const maxImarisRam = resourcePolicy?.max_imaris_ram_gb ?? 10
  const availRam = resourceSample?.available_ram_gb ?? imarisEnv?.system.available_ram_gb ?? 0
  const totalRam = resourceSample?.total_ram_gb ?? imarisEnv?.system.total_ram_gb ?? 16
  const sysDisk = resourceSample?.system_disk_free_gb
  const outDisk = resourceSample?.output_disk_free_gb

  const envBadgeText = isRunning
    ? `Imaris 跑批中 (${doneCount}/${queueRows.length})`
    : imarisEnv?.xt?.xt_ok
    ? `ImarisXT ${imarisEnv.xt.version || '10.1'} READY`
    : imarisEnv?.imaris_found
    ? 'Imaris 已定位 · 待自检'
    : 'Imaris 未配置'

  return (
    <div
      className="shrink-0 border-t select-none transition-all duration-200"
      style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
    >
      {/* Ultra-slim Hoppscotch-style telemetry status strip */}
      <div
        role="button"
        tabIndex={0}
        aria-expanded={expanded}
        aria-label={expanded ? '收起实时遥测与队列面板' : '展开实时遥测与队列面板'}
        onClick={() => setExpanded((v) => !v)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            setExpanded((v) => !v)
          }
        }}
        className="h-8 px-3.5 flex items-center justify-between gap-3 text-[11.5px] cursor-pointer hover:bg-[var(--bg-hover)]"
      >
        <div className="flex items-center gap-3 min-w-0">
          <span className="flex items-center gap-1.5 font-semibold shrink-0">
            <Terminal className="w-3.5 h-3.5 text-emerald-500" />
            <span>实时遥测与队列</span>
          </span>
          <span
            className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10.5px] font-mono-num shrink-0 ${
              isRunning ? 'animate-pulse' : ''
            }`}
            style={{
              background: isRunning
                ? 'var(--accent-soft)'
                : imarisEnv?.xt?.xt_ok
                ? 'var(--ok-soft)'
                : 'var(--warn-soft)',
              color: isRunning
                ? 'var(--accent-text)'
                : imarisEnv?.xt?.xt_ok
                ? 'var(--ok)'
                : 'var(--warn)',
            }}
          >
            <span
              className="w-1.5 h-1.5 rounded-full"
              style={{
                background: isRunning
                  ? 'var(--accent)'
                  : imarisEnv?.xt?.xt_ok
                  ? 'var(--ok)'
                  : 'var(--warn)',
              }}
            />
            {envBadgeText}
          </span>
          <span className="hidden md:inline-flex items-center gap-1 text-[11px] font-mono-num truncate" style={{ color: 'var(--text-muted)' }}>
            <ShieldCheck className="w-3 h-3 text-emerald-500 shrink-0" />
            {analysis?.running && analysis.stage
              ? analysis.stage
              : 'SHA-256 严检 · 独立 .ims 原子交付'}
          </span>
        </div>

        <div className="flex items-center gap-3 shrink-0 font-mono-num text-[11px]" style={{ color: 'var(--text-secondary)' }}>
          <span className="hidden sm:inline-flex items-center gap-1">
            <Cpu className="w-3 h-3 text-amber-500" />
            Imaris {fmt(imarisRam)}G
          </span>
          <span className="hidden sm:inline-flex items-center gap-1">
            <HardDrive className="w-3 h-3 text-sky-500" />
            C: {fmt(sysDisk)}G
          </span>
          <button
            onClick={(e) => {
              e.stopPropagation()
              if (isRunning) onStopBatch()
              else onStartBatch()
            }}
            className="flex items-center gap-1 px-2 h-5 rounded text-[10.5px] font-semibold text-white"
            style={{ background: isRunning ? 'var(--danger)' : '#10b981' }}
          >
            {isRunning ? <Square className="w-2.5 h-2.5 fill-current" /> : <Play className="w-2.5 h-2.5 fill-current" />}
            {isRunning ? '停止' : '跑批'}
          </button>
          <span style={{ color: 'var(--text-muted)' }}>
            {expanded ? <ChevronDown className="w-4 h-4" /> : <ChevronUp className="w-4 h-4" />}
          </span>
        </div>
      </div>

      {/* Expandable Hoppscotch Console + Resource Drawer */}
      {expanded && (
        <div
          className="h-[176px] border-t grid grid-cols-1 lg:grid-cols-[1.6fr_1fr] overflow-hidden"
          style={{ background: '#0d1016', borderColor: 'var(--border-hairline)', color: '#cbd5e1' }}
        >
          {/* Left: Logs / Queue Switcher */}
          <div className="flex flex-col min-h-0 border-r border-white/10">
            <div className="h-7 px-3 flex items-center justify-between border-b border-white/10 text-[11px]">
              <div className="flex items-center gap-3">
                <button
                  onClick={() => setTab('logs')}
                  className={tab === 'logs' ? 'text-emerald-400 font-semibold' : 'text-slate-400 hover:text-slate-200'}
                >
                  事件日志 ({logs.length})
                </button>
                <button
                  onClick={() => setTab('queue')}
                  className={tab === 'queue' ? 'text-emerald-400 font-semibold' : 'text-slate-400 hover:text-slate-200'}
                >
                  批次视野队列 ({doneCount}/{queueRows.length})
                </button>
              </div>
              <span className="font-mono-num text-[10.5px] text-slate-500">原始 OIB/ND2/IMS 全程只读</span>
            </div>
            <div className="flex-1 overflow-y-auto px-3 py-2 font-mono-num text-[11px] space-y-1">
              {tab === 'logs' ? (
                logs.length > 0 ? (
                  logs.map((l) => (
                    <div key={l.id} className="flex items-start gap-2 leading-relaxed">
                      <span className="text-slate-500 shrink-0">[{l.time}]</span>
                      <span
                        className="font-bold shrink-0 w-10"
                        style={{
                          color:
                            l.level === 'PASS'
                              ? '#34d399'
                              : l.level === 'RUN'
                              ? '#38bdf8'
                              : l.level === 'WARN'
                              ? '#fbbf24'
                              : '#a5b4fc',
                        }}
                      >
                        {l.level}
                      </span>
                      <span className="text-slate-300">{l.text}</span>
                    </div>
                  ))
                ) : (
                  <div className="text-slate-500 py-4">暂无运行事件</div>
                )
              ) : queueRows.length > 0 ? (
                queueRows.map((q, idx) => {
                  const sm = STATUS_META[q.status as EffectiveFieldStatus]
                  return (
                    <div
                      key={q.source || q.id || idx}
                      className="flex items-center justify-between gap-2 py-0.5 border-b border-white/5"
                    >
                      <span className="truncate text-slate-200 max-w-[200px]">{q.image || q.name || q.source}</span>
                      <span className="text-slate-400 truncate flex-1">
                        {[q.group, q.mouse_id].filter(Boolean).join(' · ')}
                        {q.error ? ` — ${q.error}` : ''}
                      </span>
                      <span
                        className="inline-flex items-center gap-1 shrink-0"
                        style={{ color: sm ? sm.dot : '#38bdf8' }}
                      >
                        <span aria-hidden="true">{sm ? sm.glyph : '•'}</span>
                        {sm ? sm.label : q.status}
                      </span>
                    </div>
                  )
                })
              ) : (
                <div className="text-slate-500 py-4">当前尚无已冻结或运行中的视野队列</div>
              )}
            </div>
          </div>

          {/* Right: Live Hardware Watermarks */}
          <div className="p-3 flex flex-col justify-between text-[11px]">
            {[
              {
                label: 'Imaris 进程内存',
                val: `${fmt(imarisRam, 2)} / ${fmt(maxImarisRam, 1)} GB`,
                pct: maxImarisRam > 0 ? (imarisRam / maxImarisRam) * 100 : 0,
                color: imarisRam > maxImarisRam ? '#ef4444' : '#fbbf24',
              },
              {
                label: '系统可用内存',
                val: `${fmt(availRam, 2)} / ${fmt(totalRam, 1)} GB`,
                pct: totalRam > 0 ? (availRam / totalRam) * 100 : 0,
                color: '#34d399',
              },
              {
                label: 'C 盘 / 项目盘可用',
                val: `${fmt(sysDisk, 1)} GB / ${fmt(outDisk, 1)} GB`,
                pct: 65,
                color: '#38bdf8',
              },
            ].map((m) => (
              <div key={m.label}>
                <div className="flex items-center justify-between mb-1">
                  <span className="text-slate-400">{m.label}</span>
                  <span className="font-mono-num font-semibold text-slate-200">{m.val}</span>
                </div>
                <div className="h-1.5 rounded-full bg-white/10 overflow-hidden">
                  <div
                    className="h-full rounded-full transition-all duration-300"
                    style={{ width: `${Math.max(0, Math.min(100, m.pct))}%`, background: m.color }}
                  />
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
