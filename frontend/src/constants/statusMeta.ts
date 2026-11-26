import type { EffectiveFieldStatus } from '../types.ts'

export interface StatusMeta {
  label: string
  glyph: string
  dot: string
  badgeBg: string
  badgeText: string
}

/**
 * Centralized status metadata with color-blind-friendly shape glyphs
 * so field states never rely on color alone.
 */
export const STATUS_META: Record<EffectiveFieldStatus, StatusMeta> = {
  complete: { label: '已完成', glyph: '✓', dot: '#10b981', badgeBg: 'var(--ok-soft)', badgeText: 'var(--ok)' },
  selected: { label: '已选区', glyph: '◆', dot: '#6366f1', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  pending: { label: '有待确认框', glyph: '◔', dot: '#f59e0b', badgeBg: 'var(--warn-soft)', badgeText: 'var(--warn)' },
  unreviewed: { label: '待框选', glyph: '○', dot: '#94a3b8', badgeBg: 'var(--bg-subtle)', badgeText: 'var(--text-secondary)' },
  needs_review: { label: '样本待核对', glyph: '!', dot: '#ef4444', badgeBg: 'var(--danger-soft)', badgeText: 'var(--danger)' },
  source_alternative: { label: '重复来源', glyph: '≡', dot: '#f59e0b', badgeBg: 'var(--warn-soft)', badgeText: 'var(--warn)' },
  empty: { label: '无合格目标', glyph: '∅', dot: '#64748b', badgeBg: 'var(--bg-subtle)', badgeText: 'var(--text-muted)' },
  excluded: { label: '已排除', glyph: '⊘', dot: '#475569', badgeBg: 'var(--bg-subtle)', badgeText: 'var(--text-muted)' },
  running: { label: '统计中', glyph: '▶', dot: '#38bdf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  preparing: { label: '准备中', glyph: '▶', dot: '#38bdf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  releasing: { label: '释放中', glyph: '▶', dot: '#38bdf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  verifying: { label: '核验中', glyph: '▶', dot: '#38bdf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  exporting: { label: '导出中', glyph: '▶', dot: '#38bdf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  retrying: { label: '重试中', glyph: '↻', dot: '#f59e0b', badgeBg: 'var(--warn-soft)', badgeText: 'var(--warn)' },
  queued: { label: '待运行', glyph: '⋯', dot: '#818cf8', badgeBg: 'var(--accent-soft)', badgeText: 'var(--accent-text)' },
  stopped: { label: '已停止', glyph: '⏸', dot: '#f59e0b', badgeBg: 'var(--warn-soft)', badgeText: 'var(--warn)' },
  failed: { label: '失败', glyph: '✕', dot: '#ef4444', badgeBg: 'var(--danger-soft)', badgeText: 'var(--danger)' },
  needs_repair: { label: '需要修复', glyph: '⚠', dot: '#ef4444', badgeBg: 'var(--danger-soft)', badgeText: 'var(--danger)' },
}
