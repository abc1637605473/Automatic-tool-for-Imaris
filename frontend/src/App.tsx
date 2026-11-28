import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  FileDown,
  Loader2,
  Radio,
  Trash2,
  X,
} from 'lucide-react'
import type {
  BackendAnalysisStatus,
  BackendDeletePreviewPlan,
  BackendDirectory,
  BackendEnvironmentStatus,
  BackendField,
  BackendMethod,
  BackendProject,
  BackendResourcePolicy,
  BackendResourcesResponse,
  BackendSample,
  BackendSampleConfig,
  DirectoryGroupMode,
  DrawerType,
  LogEntry,
  NavTab,
  OrgMode,
  RamSample,
  ResetOptions,
  Theme,
} from './types'
import { api, ApiError } from './api/client'
import {
  applyFieldUndo,
  applySaveResponse,
  reconcileServerState,
  remapUndoStack,
  resolveMergedProjectConflicts,
  hasDeletedFieldConflict,
  type RoiUndoEntry,
  type StateMergeConflict,
} from './utils/stateSync'
import { shouldApplyAnalysisResponse } from './utils/analysisRouting'
import { Sidebar } from './components/Sidebar'
import { CommandPalette } from './components/CommandPalette'
import { SelectWorkspace } from './components/SelectWorkspace'
import { DataWorkspace } from './components/DataWorkspace'
import { MethodWorkspace } from './components/MethodWorkspace'
import { AnalysisWorkspace } from './components/AnalysisWorkspace'
import { SlideDrawer } from './components/SlideDrawer'
import { DirectoryImportModal } from './components/DirectoryImportModal'
import { BottomTelemetryDrawer } from './components/BottomTelemetryDrawer'

const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v))
const EMPTY_FIELDS: BackendField[] = []

export default function App() {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem('moab2-theme')
      return saved === 'dark' ? 'dark' : 'light'
    } catch {
      return 'light'
    }
  })
  const [activeTab, setActiveTab] = useState<NavTab>('select')
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(() => window.innerWidth < 1380)
  const [commandOpen, setCommandOpen] = useState(false)
  const [drawer, setDrawer] = useState<DrawerType>(null)
  const [directoryModalOpen, setDirectoryModalOpen] = useState(false)

  // Real Backend State
  const [bootLoading, setBootLoading] = useState(true)
  const [bootError, setBootError] = useState<string | null>(null)
  const [project, setProject] = useState<BackendProject | null>(null)
  const [toolRoot, setToolRoot] = useState('')
  const [supportsRunOutput, setSupportsRunOutput] = useState(true)
  const [canRestoreReset, setCanRestoreReset] = useState(false)
  const [directories, setDirectories] = useState<BackendDirectory[]>([])
  const [analysis, setAnalysis] = useState<BackendAnalysisStatus | null>(null)
  const [viewedBatch, setViewedBatch] = useState('')
  const [imarisEnv, setImarisEnv] = useState<BackendEnvironmentStatus | null>(null)
  const [resourcesData, setResourcesData] = useState<BackendResourcesResponse | null>(null)
  const [ramSeries, setRamSeries] = useState<RamSample[]>([])
  const [logs, setLogs] = useState<LogEntry[]>([])

  // Selection & Canvas State
  const [activeFieldId, setActiveFieldId] = useState('')
  const [openFieldIds, setOpenFieldIds] = useState<string[]>([])
  const [selectedRoiId, setSelectedRoiId] = useState<string | null>(null)
  const [preparingPreview, setPreparingPreview] = useState(false)
  const [previewVersion, setPreviewVersion] = useState(0)
  const [undoStack, setUndoStack] = useState<RoiUndoEntry[]>([])

  // Save & Dialog UI State
  const [saveStatus, setSaveStatus] = useState<'saved' | 'saving' | 'error'>('saved')
  const [busyLabel, setBusyLabel] = useState<string | null>(null)
  const [switchingBatch, setSwitchingBatch] = useState(false)
  const [batchLoadError, setBatchLoadError] = useState<string | null>(null)
  const [toast, setToast] = useState<string | null>(null)
  const [alertBox, setAlertBox] = useState<{ title: string; text: string } | null>(null)
  const [conflictContext, setConflictContext] = useState<{
    serverState: BackendProject
    mergedState: BackendProject
    conflicts: StateMergeConflict[]
    remappedRoiIds: Record<string, Record<string, string>>
    foldedRemoteRoiIds: Record<string, string[]>
  } | null>(null)
  const [deletePlan, setDeletePlan] = useState<BackendDeletePreviewPlan | null>(null)
  const [backendOffline, setBackendOffline] = useState(false)

  // Refs for optimistic-lock debounced autosave queue
  const projectRef = useRef<BackendProject | null>(null)
  const activeFieldIdRef = useRef('')
  activeFieldIdRef.current = activeFieldId
  const dirtyRef = useRef(false)
  const conflictPausedRef = useRef(false)
  const editVersionRef = useRef(0)
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const saveFlightRef = useRef<Promise<void> | null>(null)
  const viewedBatchRef = useRef('')
  const autoPreparedRef = useRef<Set<string>>(new Set())
  const pollFailCountRef = useRef(0)

  useEffect(() => {
    viewedBatchRef.current = viewedBatch
  }, [viewedBatch])

  const showToast = useCallback((msg: string) => setToast(msg), [])

  const pushLog = useCallback((level: LogEntry['level'], text: string) => {
    const time = new Date().toTimeString().slice(0, 8)
    setLogs((prev) => [{ id: `l-${Date.now()}-${Math.random()}`, time, level, text }, ...prev].slice(0, 60))
  }, [])

  const handleError = useCallback(
    (err: unknown, title = '请检查') => {
      const msg = err instanceof Error ? err.message : String(err)
      console.error(err)
      pushLog('WARN', msg)
      if (conflictPausedRef.current && msg.includes('REVISION_CONFLICT')) {
        return
      }
      setAlertBox({ title, text: msg })
    },
    [pushLog]
  )

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(null), 3200)
    return () => clearTimeout(t)
  }, [toast])

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    try {
      localStorage.setItem('moab2-theme', theme)
    } catch {
      // ignore
    }
  }, [theme])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((o) => !o)
      } else if (
        e.key === '?' &&
        document.activeElement?.tagName !== 'INPUT' &&
        document.activeElement?.tagName !== 'TEXTAREA' &&
        document.activeElement?.tagName !== 'SELECT'
      ) {
        e.preventDefault()
        setDrawer((d) => (d === 'shortcuts' ? null : 'shortcuts'))
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  // Accept server state cleanly via 3-way merge + monotonic fetch sequence & keep active/open field IDs valid
  const acceptState = useCallback(
    (next: BackendProject, opts?: { force?: boolean; expectedVersion?: number; fetchSeq?: number }) => {
      if (opts?.fetchSeq !== undefined && opts.fetchSeq < lastAppliedStateSeqRef.current) {
        return projectRef.current ?? next
      }
      const force = Boolean(opts?.force)
      if (!force && conflictPausedRef.current) {
        return projectRef.current ?? next
      }
      if (force) {
        lastAppliedStateSeqRef.current = ++stateFetchSeqRef.current
      }
      const startVersion = opts?.expectedVersion ?? editVersionRef.current
      const res = reconcileServerState({
        base: baseProjectRef.current,
        local: projectRef.current,
        server: next,
        dirty: dirtyRef.current,
        saveInFlight: saveFlightRef.current !== null,
        startVersion,
        currentVersion: editVersionRef.current,
        force,
      })
      if (res.ignored) {
        return projectRef.current ?? next
      }
      if (opts?.fetchSeq !== undefined) {
        lastAppliedStateSeqRef.current = Math.max(lastAppliedStateSeqRef.current, opts.fetchSeq)
      }

      baseProjectRef.current = clone(res.nextBase)
      const targetState = res.conflicts.length ? (projectRef.current ?? res.next) : res.next
      projectRef.current = targetState
      setProject(targetState)

      const remapEntries = Object.entries(res.remappedRoiIds)
      const foldedEntries = Object.entries(res.foldedRemoteRoiIds)
      if (!res.conflicts.length && (remapEntries.length > 0 || foldedEntries.length > 0)) {
        setUndoStack((prev) => remapUndoStack(prev, res.remappedRoiIds, res.foldedRemoteRoiIds))
        const activeRemap = res.remappedRoiIds[activeFieldIdRef.current]
        if (activeRemap) {
          setSelectedRoiId((prev) => (prev && activeRemap[prev] ? activeRemap[prev] : prev))
        }
        if (remapEntries.length > 0) {
          const pairSummary = remapEntries
            .flatMap(([, m]) => Object.entries(m).map(([oldId, newId]) => `${oldId}→${newId}`))
            .join('、')
          showToast(`检测到同一视野并发新建 ROI，已自动重编并保留双方选区（${pairSummary}）`)
        }
      }

      if (res.conflicts.length > 0) {
        if (saveTimerRef.current) {
          clearTimeout(saveTimerRef.current)
          saveTimerRef.current = null
        }
        conflictPausedRef.current = true
        dirtyRef.current = true
        setSaveStatus('error')
        setConflictContext({
          serverState: clone(next),
          mergedState: clone(res.next),
          conflicts: res.conflicts,
          remappedRoiIds: res.remappedRoiIds,
          foldedRemoteRoiIds: res.foldedRemoteRoiIds,
        })
        const lines = res.conflicts
          .slice(0, 6)
          .map((c) => `• ${c.label}\n  本地：${JSON.stringify(c.localValue)}\n  服务端：${JSON.stringify(c.serverValue)}`)
        setAlertBox({
          title: '检测到并发编辑冲突（已保留本地草稿）',
          text:
            '其他标签页或会话同时修改了相同字段，已暂停过期自动保存并保留双方值；您可下方选择采用本地、采用服务端或重新载入：\n\n' +
            lines.join('\n'),
        })
      } else {
        conflictPausedRef.current = false
        setConflictContext(null)
        if (res.replaced) {
          dirtyRef.current = false
          if (saveTimerRef.current) {
            clearTimeout(saveTimerRef.current)
            saveTimerRef.current = null
          }
          setSaveStatus('saved')
        }
      }

      const validIds = new Set(targetState.fields.map((f) => f.id))
      setOpenFieldIds((prev) => {
        const kept = prev.filter((id) => validIds.has(id))
        if (kept.length > 0) return kept
        return targetState.fields.length > 0 ? [targetState.fields[0].id] : []
      })
      setActiveFieldId((prev) => {
        if (prev && validIds.has(prev)) return prev
        return targetState.fields[0]?.id || ''
      })
      return targetState
    },
    [showToast]
  )

  const baseProjectRef = useRef<BackendProject | null>(null)
  const stateFetchSeqRef = useRef(0)
  const lastAppliedStateSeqRef = useRef(0)
  const analysisReqSeqRef = useRef(0)
  const runningNoticeShownRef = useRef(false)
  const wasOfflineRef = useRef(false)
  const previewAbortRef = useRef<AbortController | null>(null)
  const previewReqSeqRef = useRef(0)
  const analysisPollInFlightRef = useRef(false)

  const conflictContextRef = useRef<typeof conflictContext>(null)
  conflictContextRef.current = conflictContext

  // Optimistic-lock autosave queue (named inner flush avoids self-reference immutability lint)
  const saveNow = useCallback(async () => {
    async function flush(): Promise<void> {
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      if (conflictPausedRef.current) throw new Error('请先处理并发保存冲突，当前选区草稿已保留。')
      if (!projectRef.current) return
      if (saveFlightRef.current) {
        await saveFlightRef.current
        if (conflictPausedRef.current || dirtyRef.current) return flush()
        return
      }
      if (!dirtyRef.current) return

      setSaveStatus('saving')
      const flight = (async () => {
        while (dirtyRef.current && projectRef.current && !conflictPausedRef.current) {
          const snapshot = clone(projectRef.current)
          const version = editVersionRef.current
          dirtyRef.current = false
          try {
            const res = await api.saveState(snapshot)
            const applied = applySaveResponse({
              current: projectRef.current,
              base: baseProjectRef.current,
              saved: res.state,
              versionMatches: version === editVersionRef.current,
            })
            baseProjectRef.current = clone(applied.nextBase)
            if (applied.downgradedIgnored) {
              const hasDiff =
                JSON.stringify(applied.next) !== JSON.stringify(applied.nextBase)
              if (hasDiff) {
                dirtyRef.current = true
              } else if (!dirtyRef.current) {
                setSaveStatus('saved')
              }
            } else {
              lastAppliedStateSeqRef.current = ++stateFetchSeqRef.current
              if (version === editVersionRef.current) {
                projectRef.current = applied.next
                setProject(applied.next)
              } else if (projectRef.current) {
                projectRef.current.revision = applied.next.revision
              }
            }
            if (res.running_batch_notice && !runningNoticeShownRef.current) {
              runningNoticeShownRef.current = true
              showToast(res.running_batch_notice)
            } else if (!res.running_batch_notice) {
              runningNoticeShownRef.current = false
            }
            if (!dirtyRef.current && (version === editVersionRef.current || applied.downgradedIgnored)) {
              setSaveStatus('saved')
            }
          } catch (err) {
            dirtyRef.current = true
            setSaveStatus('error')
            const msg = err instanceof Error ? err.message : String(err)
            if (conflictPausedRef.current) {
              throw err
            }
            if (msg.includes('REVISION_CONFLICT')) {
              if (saveTimerRef.current) {
                clearTimeout(saveTimerRef.current)
                saveTimerRef.current = null
              }
              conflictPausedRef.current = true
              try {
                const latestResp = await api.getState()
                const curLocal = projectRef.current
                if (curLocal) {
                  const preview = reconcileServerState({
                    base: baseProjectRef.current,
                    local: curLocal,
                    server: latestResp.state,
                    dirty: true,
                    saveInFlight: false,
                    startVersion: editVersionRef.current,
                    currentVersion: editVersionRef.current,
                    force: false,
                  })
                  setConflictContext({
                    serverState: clone(latestResp.state),
                    mergedState: clone(preview.next),
                    conflicts: preview.conflicts,
                    remappedRoiIds: preview.remappedRoiIds,
                    foldedRemoteRoiIds: preview.foldedRemoteRoiIds,
                  })
                  const detailLines: string[] = []
                  if (preview.conflicts.length > 0) {
                    for (const c of preview.conflicts.slice(0, 6)) {
                      detailLines.push(
                        `• ${c.label}\n  本地：${JSON.stringify(c.localValue)}\n  服务端：${JSON.stringify(c.serverValue)}`
                      )
                    }
                  } else {
                    detailLines.push(
                      `• 本地草稿版本：第 ${curLocal.revision} 版\n• 服务端已保存版本：第 ${latestResp.state.revision} 版`
                    )
                    for (const lf of curLocal.fields) {
                      const sf = latestResp.state.fields.find((x) => x.id === lf.id)
                      if (!sf) continue
                      if (JSON.stringify(lf.rois) !== JSON.stringify(sf.rois)) {
                        detailLines.push(
                          `• ${lf.name} 选区对比\n  本地草稿：${JSON.stringify(lf.rois.map((r) => ({ id: r.id, roi: r.roi, note: r.note })))}\n  服务端已保存：${JSON.stringify(sf.rois.map((r) => ({ id: r.id, roi: r.roi, note: r.note })))}`
                        )
                      }
                    }
                  }
                  setAlertBox({
                    title: '检测到并发保存冲突（已暂停过期自动保存）',
                    text: `${msg}\n\n已自动读取服务端最新第 ${latestResp.state.revision} 版并保留双方值，可在下方选择合并、采用服务端或重新载入：\n${detailLines.join('\n')}`,
                  })
                }
              } catch {
                conflictPausedRef.current = false
                throw new Error('暂时无法读取服务端版本。本地草稿已保留，请重新同步后再试。')
              }
            }
            throw err
          }
        }
      })()

      saveFlightRef.current = flight
      try {
        await flight
      } finally {
        saveFlightRef.current = null
      }
    }
    return flush()
  }, [showToast])

  // Protect unsaved ROI / project edits from accidental tab/window close
  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (dirtyRef.current || saveFlightRef.current !== null) {
        e.preventDefault()
        e.returnValue = ''
      }
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [])

  // Close Delete / Alert modals with Escape key
  useEffect(() => {
    if (!deletePlan && !alertBox) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (alertBox) setAlertBox(null)
        else if (deletePlan) setDeletePlan(null)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [deletePlan, alertBox])

  const mutateProject = useCallback(
    (updater: (draft: BackendProject) => void) => {
      if (!projectRef.current) return
      const draft = clone(projectRef.current)
      updater(draft)
      projectRef.current = draft
      setProject(draft)
      dirtyRef.current = true
      editVersionRef.current += 1
      if (conflictPausedRef.current) {
        if (saveTimerRef.current) {
          clearTimeout(saveTimerRef.current)
          saveTimerRef.current = null
        }
        setSaveStatus('error')
        return
      }
      setSaveStatus('saving')
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current)
      saveTimerRef.current = setTimeout(() => {
        saveNow().catch((e) => handleError(e))
      }, 380)
    },
    [saveNow, handleError]
  )

  const handleResolveConflict = useCallback(
    async (action: 'merge_keep_local' | 'merge_keep_server' | 'reload_server') => {
      const ctx = conflictContextRef.current
      if (!ctx) {
        setAlertBox(null)
        return
      }
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current)
        saveTimerRef.current = null
      }
      let latestServer = ctx.serverState
      try {
        const latestResp = await api.getState()
        if (latestResp?.state) {
          latestServer = latestResp.state
        }
      } catch {
        // fallback to cached conflict snapshot if transient fetch fails
      }
      if (action === 'reload_server') {
        conflictPausedRef.current = false
        setConflictContext(null)
        setAlertBox(null)
        acceptState(latestServer, { force: true })
        showToast(`已重新载入服务端第 ${latestServer.revision} 版`)
        return
      }
      const curLocal = projectRef.current ?? ctx.mergedState
      const freshPreview = reconcileServerState({
        base: baseProjectRef.current,
        local: curLocal,
        server: latestServer,
        dirty: true,
        saveInFlight: false,
        startVersion: editVersionRef.current,
        currentVersion: editVersionRef.current,
        force: false,
      })
      if (action === 'merge_keep_local' && hasDeletedFieldConflict(freshPreview.conflicts)) {
        setConflictContext({
          serverState: clone(latestServer),
          mergedState: clone(freshPreview.next),
          conflicts: freshPreview.conflicts,
          remappedRoiIds: freshPreview.remappedRoiIds,
          foldedRemoteRoiIds: freshPreview.foldedRemoteRoiIds,
        })
        setAlertBox({
          title: '服务端已删除含本地修改的视野',
          text: '可先导出本地草稿，再采用服务端冲突值或重新载入。',
        })
        return
      }
      const resolved = resolveMergedProjectConflicts(
        freshPreview.next,
        latestServer,
        action === 'merge_keep_local' ? 'keep_local' : 'keep_server',
        freshPreview.conflicts
      )
      if (
        Object.keys(freshPreview.remappedRoiIds).length > 0 ||
        Object.keys(freshPreview.foldedRemoteRoiIds).length > 0
      ) {
        setUndoStack((prev) =>
          remapUndoStack(prev, freshPreview.remappedRoiIds, freshPreview.foldedRemoteRoiIds)
        )
        const activeRemap = freshPreview.remappedRoiIds[activeFieldIdRef.current]
        if (activeRemap) {
          setSelectedRoiId((prev) => (prev && activeRemap[prev] ? activeRemap[prev] : prev))
        }
      }
      baseProjectRef.current = clone(latestServer)
      projectRef.current = resolved
      setProject(resolved)
      conflictPausedRef.current = false
      dirtyRef.current = JSON.stringify(resolved) !== JSON.stringify(latestServer)
      editVersionRef.current += 1
      if (dirtyRef.current) {
        try {
          await saveNow()
          setConflictContext(null)
          setAlertBox(null)
          showToast(
            action === 'merge_keep_local'
              ? '已合并双方修改并完成保存'
              : '已采用服务端冲突项并保存其余本地修改'
          )
        } catch (e) {
          conflictPausedRef.current = true
          handleError(e)
        }
      } else {
        setConflictContext(null)
        setAlertBox(null)
        setSaveStatus('saved')
        showToast('已同步至服务端最新版本')
      }
    },
    [acceptState, saveNow, showToast, handleError]
  )

  const exportConflictDraft = () => {
    const local = projectRef.current
    if (!local) return
    const url = URL.createObjectURL(new Blob([JSON.stringify(local, null, 2)], { type: 'application/json' }))
    const download = document.createElement('a')
    download.href = url
    download.download = 'moab2-local-draft.json'
    download.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const deletedFieldConflict = hasDeletedFieldConflict(conflictContext?.conflicts ?? [])

  // Refresh helpers
  const versionCheckedRef = useRef(false)
  const refreshState = useCallback(async () => {
    const startVersion = editVersionRef.current
    const fetchSeq = ++stateFetchSeqRef.current
    const resp = await api.getState()
    if (!versionCheckedRef.current) {
      versionCheckedRef.current = true
      const feVer = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '0.4.1'
      const beVer = String(resp.version || '').trim()
      if (beVer && feVer !== beVer) {
        const msg = `前端版本 (v${feVer}) 与本地后端版本 (v${beVer}) 不一致，请确认已同步重新构建部署`
        pushLog('WARN', msg)
        showToast(msg)
      }
      if (resp.state.recovered_from_backup) {
        const recMsg = `检测到 project.json 异常，后端已自动从历史快照 (${resp.state.recovered_from_backup.snapshot || '默认状态'}) 恢复`
        pushLog('WARN', recMsg)
        showToast(recMsg)
      }
    }
    setToolRoot(resp.root)
    setSupportsRunOutput(!!resp.supports_run_output)
    setCanRestoreReset(!!resp.can_restore_reset)
    return acceptState(resp.state, { expectedVersion: startVersion, fetchSeq })
  }, [acceptState, pushLog, showToast])

  const refreshDirectories = useCallback(async () => {
    const cfg = await api.getDirectories()
    setDirectories(cfg.sources || [])
  }, [])

  const refreshEnvironment = useCallback(async () => {
    const env = await api.getEnvironment()
    setImarisEnv(env)
    return env
  }, [])

  const refreshResources = useCallback(async () => {
    const res = await api.getResources()
    setResourcesData(res)
    if (res.sample) {
      const label = new Date().toTimeString().slice(3, 8)
      setRamSeries((prev) =>
        [
          ...prev,
          {
            label,
            imarisGb: Number((res.sample.imaris_ram_gb || 0).toFixed(2)),
            availGb: Number((res.sample.available_ram_gb || 0).toFixed(2)),
          },
        ].slice(-20)
      )
    }
    return res
  }, [])

  const refreshAnalysis = useCallback(async (runOverride?: string) => {
    const reqSeq = ++analysisReqSeqRef.current
    const targetRun = runOverride !== undefined ? runOverride : viewedBatchRef.current
    try {
      const s = await api.getAnalysis(targetRun || undefined)
      if (!shouldApplyAnalysisResponse(reqSeq, analysisReqSeqRef.current, targetRun, viewedBatchRef.current)) {
        return s
      }
      setBatchLoadError(null)
      pollFailCountRef.current = 0
      if (wasOfflineRef.current) {
        wasOfflineRef.current = false
        setBackendOffline(false)
        if (dirtyRef.current) {
          saveNow()
            .then(() => showToast('后端已恢复连接，未保存的选区修改已自动同步'))
            .catch((e) => handleError(e))
        } else {
          refreshState()
            .then(() => showToast('本地后端已恢复连接并同步最新状态'))
            .catch((e) => handleError(e))
        }
      } else {
        setBackendOffline(false)
      }
      setAnalysis(s)
      if (s.resources) {
        const label = new Date().toTimeString().slice(3, 8)
        setRamSeries((prev) =>
          [
            ...prev,
            {
              label,
              imarisGb: Number((s.resources!.imaris_ram_gb || 0).toFixed(2)),
              availGb: Number((s.resources!.available_ram_gb || 0).toFixed(2)),
            },
          ].slice(-20)
        )
      }
      return s
    } catch (err) {
      if (reqSeq !== analysisReqSeqRef.current || (targetRun || '') !== (viewedBatchRef.current || '')) throw err
      if (runOverride !== undefined) {
        setBatchLoadError(err instanceof Error ? err.message : String(err))
      }
      if (err instanceof TypeError || (err instanceof ApiError && err.status >= 502 && err.status <= 504)) {
        pollFailCountRef.current += 1
        if (pollFailCountRef.current >= 2) {
          wasOfflineRef.current = true
          setBackendOffline(true)
        }
      } else {
        pollFailCountRef.current = 0
      }
      throw err
    } finally {
      if (reqSeq === analysisReqSeqRef.current) {
        setSwitchingBatch(false)
      }
    }
  }, [saveNow, refreshState, showToast, handleError])

  // Preview preparation with AbortController + monotonic sequence guard
  const prepareFieldPreview = useCallback(
    async (fieldId: string) => {
      previewAbortRef.current?.abort()
      const ctrl = new AbortController()
      previewAbortRef.current = ctrl
      const seq = ++previewReqSeqRef.current
      setPreparingPreview(true)
      try {
        await saveNow()
        if (ctrl.signal.aborted) return
        await api.preparePreview(fieldId, { signal: ctrl.signal })
        if (ctrl.signal.aborted) return
        await refreshState()
        if (seq === previewReqSeqRef.current) setPreviewVersion((version) => version + 1)
        pushLog('INFO', `浏览图已准备就绪 (${fieldId})`)
      } catch (e) {
        if (ctrl.signal.aborted || (e instanceof DOMException && e.name === 'AbortError')) return
        handleError(e)
      } finally {
        if (previewReqSeqRef.current === seq) {
          setPreparingPreview(false)
        }
      }
    },
    [saveNow, refreshState, pushLog, handleError]
  )

  useEffect(() => {
    return () => {
      previewAbortRef.current?.abort()
    }
  }, [])

  // Initial bootstrap
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const st = await refreshState()
        await Promise.all([
          refreshDirectories().catch(() => {}),
          refreshEnvironment().catch(() => {}),
          refreshResources().catch(() => {}),
          refreshAnalysis('').catch(() => {}),
        ])
        if (!alive) return
        setBootLoading(false)
        pushLog('INFO', `已连接本地后端 · ${st.fields.length} 个已登记视野 · rev ${st.revision}`)
        if (st.fields.length > 0) {
          const first = st.fields[0]
          setActiveFieldId(first.id)
          setOpenFieldIds([first.id])
          setSelectedRoiId(first.rois[0]?.id || null)
          if (!first.preview_ready) {
            autoPreparedRef.current.add(`${first.id}:0`)
            prepareFieldPreview(first.id)
          }
        }
      } catch (e: unknown) {
        if (!alive) return
        setBootError(e instanceof Error ? e.message : '无法连接到本地后端服务')
        setBootLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  // Periodic polling for analysis & live resource telemetry (with in-flight overlap guard)
  useEffect(() => {
    const fast = activeTab === 'analysis' || Boolean(analysis?.running)
    const intervalMs = fast ? 1600 : 6000
    const timer = setInterval(() => {
      if (analysisPollInFlightRef.current) return
      analysisPollInFlightRef.current = true
      refreshAnalysis()
        .catch(() => {})
        .finally(() => {
          analysisPollInFlightRef.current = false
        })
    }, intervalMs)
    return () => clearInterval(timer)
  }, [activeTab, analysis?.running, refreshAnalysis])

  // Refresh data/environment/resources when entering specific tabs or drawers
  useEffect(() => {
    if (activeTab === 'data') {
      refreshDirectories().catch(() => {})
    } else if (activeTab === 'analysis') {
      refreshEnvironment().catch(() => {})
      refreshResources().catch(() => {})
      refreshAnalysis().catch(() => {})
    }
  }, [activeTab, refreshDirectories, refreshEnvironment, refreshResources, refreshAnalysis])

  useEffect(() => {
    if (drawer === 'resources' || drawer === 'reset') {
      refreshResources().catch(() => {})
    }
  }, [drawer, refreshResources])

  // Auto-prepare preview when entering Select tab on an unprepared field (e.g. after cache clear / restore)
  useEffect(() => {
    if (activeTab !== 'select' || !activeFieldId || preparingPreview || analysis?.running) return
    const f = project?.fields.find((x) => x.id === activeFieldId)
    if (!f || f.preview_ready) return
    const key = `${f.id}:${previewVersion}`
    if (autoPreparedRef.current.has(key)) return
    autoPreparedRef.current.add(key)
    prepareFieldPreview(f.id)
  }, [activeTab, activeFieldId, project?.fields, preparingPreview, analysis?.running, previewVersion, prepareFieldPreview])

  // Derived collections
  const fields = project?.fields ?? EMPTY_FIELDS
  const batchStatuses = useMemo(() => {
    if (viewedBatch) return new Map<string, string>()
    return new Map((analysis?.field_states || []).map((f) => [f.source, f.status]))
  }, [analysis?.field_states, viewedBatch])

  const missingCount = useMemo(
    () => project?.sample_review_summary?.pending_fields ?? fields.filter((f) => f.sample_review?.needs_review).length,
    [project?.sample_review_summary?.pending_fields, fields]
  )

  const reviewedCount = useMemo(
    () => fields.filter((f) => ['selected', 'empty', 'excluded'].includes(f.status)).length,
    [fields]
  )

  const totalRoiCount = useMemo(() => fields.reduce((acc, f) => acc + f.rois.length, 0), [fields])

  const effectiveResourceSample = analysis?.resources || resourcesData?.sample || null
  const effectiveResourcePolicy = resourcesData?.policy || null

  // ================= Field & ROI Handlers =================
  const handleSelectField = useCallback(
    async (id: string) => {
      if (id === activeFieldId) return
      try {
        await saveNow()
      } catch (e) {
        handleError(e)
        return
      }
      setActiveFieldId(id)
      setOpenFieldIds((prev) => (prev.includes(id) ? prev : [...prev.slice(-4), id]))
      const f = projectRef.current?.fields.find((x) => x.id === id)
      setSelectedRoiId(f?.rois[0]?.id || null)
      setUndoStack([])
      if (f && !f.preview_ready && !analysis?.running) {
        prepareFieldPreview(f.id)
      }
    },
    [activeFieldId, saveNow, handleError, analysis?.running, prepareFieldPreview]
  )

  const handleCloseFieldTab = (id: string) => {
    setOpenFieldIds((prev) => {
      const next = prev.filter((x) => x !== id)
      if (next.length === 0) return prev
      if (activeFieldId === id) {
        const fallback = next[next.length - 1]
        handleSelectField(fallback)
      }
      return next
    })
  }

  const pushUndoEntry = (entry: RoiUndoEntry) => {
    setUndoStack((prev) => [...prev.slice(-39), entry])
  }

  const handleCreateRoi = (fieldId: string, coords: [number, number, number, number, number, number]) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    if (!f) return
    const zRange = projectRef.current?.z_policy?.range || [1, 9]
    if (zRange[1] > f.size_xyz[2]) {
      handleError(new Error(`全局 Z 范围 (1–${zRange[1]}) 超出此图总层数 (${f.size_xyz[2]})，请先调整右侧全局 Z 范围。`))
      return
    }
    const num = f.next_roi_number || f.rois.length + 1
    const newId = `ROI${String(num).padStart(3, '0')}`
    const at = new Date().toISOString()
    const nextCoords: [number, number, number, number, number, number] = [
      coords[0],
      coords[1],
      coords[2],
      coords[3],
      zRange[0],
      zRange[1],
    ]
    const createdRoi = {
      id: newId,
      roi: nextCoords,
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: at,
      confirmed_at: at,
      updated_at: at,
      confirmation_source: 'draw_completed',
    }
    pushUndoEntry({
      kind: 'create',
      fieldId,
      roiId: newId,
      createdRoi: clone(createdRoi),
      prevStatus: f.status,
    })
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      if (!target) return
      target.next_roi_number = Math.max((target.next_roi_number || 1) + 1, num + 1)
      target.rois.push(createdRoi)
      target.status = 'selected'
    })
    setSelectedRoiId(newId)
    showToast(`已新建并纳入 ${newId}`)
  }

  const handleCommitRoi = (
    fieldId: string,
    roiId: string,
    coords: [number, number, number, number, number, number]
  ) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    const prevRoi = f?.rois.find((x) => x.id === roiId)
    if (!f || !prevRoi) return
    const at = new Date().toISOString()
    const afterRoi = {
      ...clone(prevRoi),
      roi: [...coords] as [number, number, number, number, number, number],
      decision: 'keep' as const,
      confirmed_at: at,
      updated_at: at,
      confirmation_source: 'manual_edit',
    }
    pushUndoEntry({
      kind: 'modify',
      fieldId,
      roiId,
      beforeRoi: clone(prevRoi),
      afterRoi,
      prevStatus: f.status,
    })
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      const r = target?.rois.find((x) => x.id === roiId)
      if (!target || !r) return
      r.roi = coords
      r.decision = 'keep'
      r.confirmed_at = at
      r.updated_at = at
      r.confirmation_source = 'manual_edit'
      target.status = 'selected'
    })
  }

  const handleToggleConfirmRoi = (fieldId: string, roiId: string, confirmed: boolean) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    const prevRoi = f?.rois.find((x) => x.id === roiId)
    if (!f || !prevRoi) return
    const at = new Date().toISOString()
    const afterRoi = {
      ...clone(prevRoi),
      decision: (confirmed ? 'keep' : 'pending') as 'keep' | 'pending',
      ...(confirmed ? { confirmed_at: at, updated_at: at } : {}),
    }
    pushUndoEntry({
      kind: 'modify',
      fieldId,
      roiId,
      beforeRoi: clone(prevRoi),
      afterRoi,
      prevStatus: f.status,
    })
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      const r = target?.rois.find((x) => x.id === roiId)
      if (!target || !r) return
      r.decision = confirmed ? 'keep' : 'pending'
      if (confirmed) {
        r.confirmed_at = at
        r.updated_at = at
        target.status = 'selected'
      }
    })
  }

  const handleUpdateRoiNote = (fieldId: string, roiId: string, note: string) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    const prevRoi = f?.rois.find((x) => x.id === roiId)
    if (!f || !prevRoi || (prevRoi.note || '') === note) return
    const at = new Date().toISOString()
    const afterRoi = { ...clone(prevRoi), note, updated_at: at }
    setUndoStack((prev) => {
      const top = prev[prev.length - 1]
      if (
        top &&
        top.kind === 'modify' &&
        top.fieldId === fieldId &&
        top.roiId === roiId &&
        JSON.stringify(top.beforeRoi.roi) === JSON.stringify(top.afterRoi.roi) &&
        top.beforeRoi.decision === top.afterRoi.decision
      ) {
        return [...prev.slice(0, -1), { ...top, afterRoi }]
      }
      return [
        ...prev.slice(-39),
        {
          kind: 'modify',
          fieldId,
          roiId,
          beforeRoi: clone(prevRoi),
          afterRoi,
          prevStatus: f.status,
        },
      ]
    })
    mutateProject((draft) => {
      const r = draft.fields.find((x) => x.id === fieldId)?.rois.find((x) => x.id === roiId)
      if (r) {
        r.note = note
        r.updated_at = at
      }
    })
  }

  const handleDeleteRoi = (fieldId: string, roiId: string) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    const prevIndex = f ? f.rois.findIndex((x) => x.id === roiId) : -1
    if (f && prevIndex >= 0) {
      pushUndoEntry({
        kind: 'delete',
        fieldId,
        roiId,
        deletedRoi: clone(f.rois[prevIndex]),
        prevIndex,
        prevStatus: f.status,
      })
    }
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      if (!target) return
      target.rois = target.rois.filter((r) => r.id !== roiId)
      if (target.rois.length === 0 && target.status === 'selected') {
        target.status = 'unreviewed'
      }
    })
    if (selectedRoiId === roiId) setSelectedRoiId(null)
    showToast(`已删除 ${roiId}`)
  }

  const handleUndoRoi = () => {
    const last = undoStack[undoStack.length - 1]
    if (!last || last.fieldId !== activeFieldId) return
    const currentField = projectRef.current?.fields.find((f) => f.id === last.fieldId)
    if (!currentField) return
    setUndoStack((prev) => prev.slice(0, -1))
    const outcome = applyFieldUndo(clone(currentField), last)
    if (outcome.applied || JSON.stringify(outcome.nextField) !== JSON.stringify(currentField)) {
      mutateProject((draft) => {
        const idx = draft.fields.findIndex((f) => f.id === last.fieldId)
        if (idx >= 0) {
          const curNext = draft.fields[idx].next_roi_number
          draft.fields[idx] = clone(outcome.nextField)
          draft.fields[idx].next_roi_number = Math.max(curNext, draft.fields[idx].next_roi_number)
        }
      })
      if (outcome.selectedRoiId !== undefined) {
        setSelectedRoiId(outcome.selectedRoiId)
      }
    }
    if (outcome.ambiguous) {
      setAlertBox({
        title: '撤销选区存在并发歧义（已保留双方草稿）',
        text: outcome.message,
      })
    }
    showToast(outcome.message)
  }

  const handleSetFieldStatus = (fieldId: string, status: BackendField['status']) => {
    const f = projectRef.current?.fields.find((x) => x.id === fieldId)
    if (!f) return
    if ((status === 'empty' || status === 'excluded') && f.rois.length > 0) {
      handleError(new Error('请先处理此视野剩余的 ROI，再标记为“无目标”或“排除”。'))
      return
    }
    if (status !== 'selected' && f.rois.some((roi) => roi.decision === 'keep')) {
      handleError(new Error('保留已纳入 ROI 的视野必须保持已选区状态。'))
      return
    }
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      if (target) target.status = status
    })
    showToast(
      status === 'empty'
        ? '已标记为无合格目标'
        : status === 'excluded'
        ? '已排除该视野'
        : '已重置为待框选'
    )
  }

  const handleUpdateFieldNote = (fieldId: string, note: string) => {
    mutateProject((draft) => {
      const target = draft.fields.find((x) => x.id === fieldId)
      if (target) target.review_note = note
    })
  }

  const handleGlobalZChange = (range: [number, number]) => {
    mutateProject((draft) => {
      draft.z_policy = { mode: 'global', range }
    })
  }

  const handleApplyGlobalZAll = () => {
    if (!projectRef.current) return
    const [z0, z1] = projectRef.current.z_policy.range
    if (!Number.isInteger(z0) || !Number.isInteger(z1) || z0 < 1 || z0 > z1) {
      handleError(new Error('全局 Z 范围无效：起始层需为正整数且不大于终止层'))
      return
    }
    const tooShallow = projectRef.current.fields.find((f) => f.rois.length > 0 && z1 > f.size_xyz[2])
    if (tooShallow) {
      handleError(new Error(`视野 ${tooShallow.name} 只有 ${tooShallow.size_xyz[2]} 层，无法应用 Z ${z0}–${z1}`))
      return
    }
    mutateProject((draft) => {
      for (const f of draft.fields) {
        for (const r of f.rois) {
          r.roi[4] = z0
          r.roi[5] = z1
          r.z_confirmed = true
          r.z_source = 'global'
        }
      }
    })
    showToast(`已将全部 ROI 同步至 Z ${z0}–${z1}`)
  }

  // ================= Field Deletion & Restore =================
  const handleRequestDeleteScope = async (scope: 'field' | 'section' | 'mouse', id: string) => {
    try {
      await saveNow()
      if (!projectRef.current) return
      const plan = await api.deleteFieldsPreview(scope, id, projectRef.current.revision)
      setDeletePlan(plan)
    } catch (e) {
      handleError(e)
    }
  }

  const handleConfirmDeleteScope = async () => {
    if (!deletePlan) return
    setBusyLabel('正在从项目移除视野记录…')
    try {
      const res = await api.deleteFields(deletePlan)
      acceptState(res.state)
      setDeletePlan(null)
      pushLog('WARN', `已移除 ${res.removed} 个视野记录（原始文件未动，可恢复）`)
      showToast(`已移除 ${res.removed} 个视野，可随时点击“恢复上次删除”`)
    } catch (e) {
      setDeletePlan(null)
      handleError(e)
    } finally {
      setBusyLabel(null)
    }
  }

  const handleRestoreLastDeleted = async () => {
    try {
      await saveNow()
      const batch = projectRef.current?.deleted_field_batches?.slice(-1)[0]
      if (!batch || !projectRef.current) return
      setBusyLabel('正在恢复视野与选区…')
      const res = await api.restoreFields(batch.id, projectRef.current.revision)
      acceptState(res.state)
      pushLog('INFO', `已恢复 ${res.restored} 个视野与选区`)
      showToast(`已恢复 ${res.restored} 个视野与选区`)
    } catch (e) {
      handleError(e)
    } finally {
      setBusyLabel(null)
    }
  }

  // ================= Directory & File Import =================
  const handleSaveAndScanDirectory = async (payload: {
    path: string
    group_mode: DirectoryGroupMode
    group: string
    recursive: boolean
    formats: string[]
  }) => {
    await saveNow()
    const saved = await api.saveDirectory(payload)
    await handleScanDirectory(saved.id)
  }

  const handleScanDirectory = async (id: string) => {
    await saveNow()
    setBusyLabel('正在扫描目录元数据并登记新视野…')
    try {
      const report = await api.scanDirectory(id)
      const st = await refreshState()
      await refreshDirectories()
      pushLog('PASS', `目录扫描完成：发现 ${report.found}，新增 ${report.added}，已有 ${report.unchanged}`)
      const issuesText = report.issues?.length
        ? `\n需要核对：\n${report.issues.map((x) => `${x.image || x.path}：${x.reason || x.error}`).join('\n')}`
        : ''
      showToast(`扫描完成：发现 ${report.found} 个文件，新增 ${report.added} 个视野`)
      if (issuesText) {
        setAlertBox({
          title: '目录扫描完成（存在需核对项）',
          text: `发现 ${report.found}，新增 ${report.added}，保留已有 ${report.unchanged}，跳过已删除 ${report.deleted_skipped || 0}。${issuesText}`,
        })
      }
      if (report.added_ids?.length > 0) {
        const firstNew = st.fields.find((f) => f.id === report.added_ids[0])
        if (firstNew) {
          setActiveFieldId(firstNew.id)
          setOpenFieldIds((prev) => [...prev.slice(-3), firstNew.id])
          if (!firstNew.preview_ready && !analysis?.running) prepareFieldPreview(firstNew.id)
        }
      }
    } finally {
      setBusyLabel(null)
    }
  }

  const handleRemoveDirectory = async (id: string) => {
    await saveNow()
    const res = await api.removeDirectory(id)
    setDirectories(res.sources || [])
    pushLog('INFO', `已移除目录记录 ${id}（原始文件未动）`)
    showToast('已移除该目录记录（磁盘原始图像未受影响）')
  }

  const handleImportPaths = async (paths: string[]) => {
    await saveNow()
    setBusyLabel('正在读取原图元数据并登记…')
    try {
      const res = await api.addPaths(paths.join('\n'))
      const st = await refreshState()
      pushLog('PASS', `直接载入完成：当前共 ${res.fields} 个已登记视野`)
      showToast(`已成功载入所选文件，当前共 ${res.fields} 个视野`)
      const latestField = st.fields[st.fields.length - 1]
      if (latestField) {
        setActiveFieldId(latestField.id)
        setOpenFieldIds((prev) => (prev.includes(latestField.id) ? prev : [...prev.slice(-3), latestField.id]))
        if (!latestField.preview_ready && !analysis?.running) prepareFieldPreview(latestField.id)
      }
    } finally {
      setBusyLabel(null)
    }
  }

  // ================= Sample Governance Mutations =================
  const handleOrgModeChange = async (mode: OrgMode) => {
    await saveNow()
    if (!projectRef.current) return
    const nextCfg: BackendSampleConfig = { ...projectRef.current.sample_config, organization_mode: mode }
    const res = await api.saveSampleConfig(nextCfg, projectRef.current.revision)
    acceptState(res.state)
    showToast(mode === 'filename_order' ? '已切换为按文件名顺序直跑模式' : '已切换为按组/鼠层级汇总模式')
  }

  const handleSaveSampleConfig = async (cfg: BackendSampleConfig) => {
    await saveNow()
    if (!projectRef.current) return
    const res = await api.saveSampleConfig(cfg, projectRef.current.revision)
    acceptState(res.state)
    showToast(`已保存 ${cfg.groups.length} 个实验组与命名规则`)
  }

  const handleSaveSampleManual = async (fieldId: string, sample: BackendSample, primary: boolean) => {
    await saveNow()
    if (!projectRef.current) return
    const res = await api.manualSample(fieldId, sample, primary, projectRef.current.revision)
    acceptState(res.state)
    const updated = res.state.fields.find((f) => f.id === fieldId)
    showToast(
      updated?.sample_review?.needs_review
        ? `已保存，仍有项待核对：${updated.sample_review.reasons.join('；')}`
        : '样本信息已保存并通过校验'
    )
  }

  const handleBatchAssign = async (payload: {
    ids: string[]
    group: string
    mouse_id: string
    section_id: string
    auto_field_id: boolean
  }) => {
    await saveNow()
    if (!projectRef.current) return
    const res = await api.batchAssignSamples(payload, projectRef.current.revision)
    acceptState(res.state)
    showToast(`已批量更新 ${payload.ids.length} 个视野的样本信息`)
  }

  const handlePreviewSamples = async (scope: 'pending' | 'current' | 'all', group: string) => {
    await saveNow()
    if (!projectRef.current) throw new Error('项目尚未加载')
    return api.previewSamples({
      revision: projectRef.current.revision,
      scope,
      id: activeFieldId || null,
      group,
    })
  }

  const handleApplySamplePreview = async (previewId: string, ids: string[]) => {
    await saveNow()
    if (!projectRef.current) return
    const res = await api.applySamplePreview(previewId, ids, projectRef.current.revision)
    acceptState(res.state)
    showToast(`已应用 ${ids.length} 个视野的规则识别结果`)
  }

  // ================= Method Mutations =================
  const handleSaveMethod = async (
    nextMethod: BackendMethod,
    confirm: boolean,
    acknowledgeTemplateDefaults = false
  ) => {
    const currentMethod = projectRef.current?.method
    if (currentMethod && JSON.stringify(nextMethod) !== JSON.stringify(currentMethod)) {
      mutateProject((draft) => {
        draft.method = clone(nextMethod)
      })
    }
    await saveNow()
    if (confirm && projectRef.current) {
      const res = await api.confirmMethod(projectRef.current.revision, acknowledgeTemplateDefaults)
      acceptState(res.state)
      pushLog('PASS', '分析方案已保存并锁定确认')
      showToast('分析方案已确认锁定，可用于 Imaris 批处理')
    } else {
      showToast('已保存方案草稿（尚未锁定）')
    }
  }

  // ================= Imaris Deployment, Calibration & Batch Control =================
  const handlePickImarisPath = async () => {
    const r = await api.pickImarisPath()
    if (r.cancelled) return
    await refreshEnvironment()
    pushLog('PASS', `已设置 Imaris 目录：${r.imaris_install || r.path}`)
    showToast(`已设置 Imaris 10.1 目录：${r.imaris_install || r.path}`)
  }

  const handleSaveImarisPath = async (rawPath: string) => {
    const r = await api.setImarisPath(rawPath.trim())
    await refreshEnvironment()
    pushLog('PASS', `Imaris 路径已验证保存：${r.imaris_install}`)
    showToast(`已保存 Imaris 目录：${r.imaris_install}`)
  }

  const handleRunXtCheck = async () => {
    setBusyLabel('正在启动并探测本机 ImarisXT 接口与授权…')
    try {
      const r = await api.runXtCheck()
      await refreshEnvironment()
      pushLog('PASS', `ImarisXT 自检通过：${r.version} (${r.imaris_install})`)
      setAlertBox({
        title: 'ImarisXT 自检通过',
        text: `版本：${r.version || 'Imaris 10.1'}\n目录：${r.imaris_install}`,
      })
    } finally {
      await refreshEnvironment().catch(() => {})
      setBusyLabel(null)
    }
  }

  const handleRestoreRegistry = async () => {
    const r = await api.restoreRegistry()
    await refreshEnvironment()
    pushLog('INFO', r.message || '已恢复原 Imaris 缓存设置')
    showToast(r.message || '已恢复原 Imaris 缓存注册表设置')
  }

  const handleStartBatch = async (skipCompleted: boolean, outputDir: string, repair = false, runId?: string) => {
    await saveNow()
    const r = await api.startAnalysis(skipCompleted, outputDir, repair, runId)
    await refreshAnalysis()
    if (r.already_running) {
      pushLog('INFO', '当前已有统计任务正在运行，请等待完成或先安全停止')
      showToast('已有统计任务正在运行中')
    } else if (r.recovered_delivery) {
      pushLog('PASS', '已完成受损交付重建（无需重跑 Imaris）')
      showToast('已完成受损交付重建（无需重跑 Imaris）')
    } else if (r.reused_complete) {
      pushLog('PASS', '选区与参数与已完成批次一致，已直接复用核验结果')
      showToast('选区和参数相同，已复用核验结果')
    } else if (repair) {
      pushLog('RUN', '已清理受损视野记录并启动修复重跑与交付重建')
      showToast('正在按受损视野重跑并重建交付')
    } else {
      pushLog('RUN', '已冻结已确认 ROI，启动原生 Imaris 10.1 逐视野统计')
      showToast('已冻结已确认 ROI，开始逐视野统计')
    }
  }

  const handleStopBatch = async () => {
    await api.stopAnalysis()
    pushLog('WARN', '已请求安全停止，将在当前安全步骤结束后停止')
    showToast('已请求在安全步骤结束后停止')
    await refreshAnalysis()
  }

  const handleVerifyBatch = async (runId?: string) => {
    const r = await api.verifyAnalysis(runId)
    await refreshAnalysis(runId !== undefined ? runId : viewedBatchRef.current)
    if (r.needs_repair) {
      pushLog('WARN', r.error || `批次 ${r.run_id} 完整性核验发现异常，已开启修复入口`)
      setAlertBox({
        title: `批次 ${r.run_id} 完整性核验发现异常`,
        text: (r.error || '统计或交付文件与核验记录不一致') + '\n\n现已为该批次开启修复按钮，可直接点击修复。',
      })
    } else if (r.recovered_statistics || r.recovered_delivery) {
      pushLog('PASS', `批次 ${r.run_id} 核验完成并已重建缺失或过时的汇总与交付`)
      showToast('核验完成并已自动重建统计汇总与交付')
    } else {
      pushLog('PASS', `批次 ${r.run_id} 完整性核验通过`)
      showToast('批次核验通过：主 IMS、统计汇总与 Excel 交付一致')
    }
  }

  const handleExportExcel = async (runId?: string) => {
    setBusyLabel('正在生成 Excel 总工作簿…')
    try {
      const r = await api.exportExcel(runId !== undefined ? runId : (viewedBatch || null))
      pushLog('PASS', `总工作簿已保存：${r.path}`)
      setAlertBox({ title: 'Excel 总工作簿已保存', text: r.path })
    } finally {
      setBusyLabel(null)
    }
  }

  const handleExportExcelByMouse = async (runId?: string) => {
    setBusyLabel('正在按小鼠分别生成独立 Excel 分册…')
    try {
      const r = await api.exportExcelByMouse(runId !== undefined ? runId : (viewedBatch || null))
      pushLog('PASS', `按鼠分册已保存 (${r.files.length} 本)：${r.directory}`)
      setAlertBox({ title: '按鼠分册已保存', text: `已保存 ${r.files.length} 本小鼠工作簿：\n${r.directory}` })
    } finally {
      setBusyLabel(null)
    }
  }

  const handleOpenAnalysisOutput = async (runId?: string) => {
    const r = await api.openAnalysisOutput(runId !== undefined ? runId : (viewedBatch || null))
    showToast(`已打开成果目录：${r.path}`)
  }

  // ================= Resources, Export & Safe Maintenance =================
  const handleSaveResources = async (policy: BackendResourcePolicy) => {
    await api.saveResources(policy)
    await refreshResources()
    pushLog('INFO', '资源与缓存安全限额已保存')
    showToast('资源限额已保存，应用于下一批次')
  }

  const handleExportReview = async () => {
    await saveNow()
    const r = await api.exportReview()
    pushLog('PASS', `已导出项目 JSON + CSV：${r.path}`)
    showToast('已保存项目 JSON 与 CSV')
    return r.path
  }

  const handleImportReview = async (obj: unknown) => {
    await saveNow()
    const r = await api.importReview(obj)
    acceptState(r.state, { force: true })
    pushLog('INFO', '已导入选区 JSON（方案需重新确认）')
    showToast('已导入选区，请重新确认通道与分析方案')
  }

  const handleImportLegacyDirectory = async (): Promise<string> => {
    await saveNow()
    const picked = await api.pickLegacyDirectory()
    if (picked.cancelled || !picked.path) return ''
    setBusyLabel('正在从旧版本工具目录迁移视野、ROI 选区与预览缓存…')
    try {
      const r = await api.importLegacyDirectory(picked.path)
      acceptState(r.state, { force: true })
      setDirectories(r.directories?.sources || [])
      setCanRestoreReset(Boolean(r.can_restore ?? r.can_restore_reset))
      setPreviewVersion((v) => v + 1)
      if (r.state.fields.length > 0) {
        const first = r.state.fields[0]
        setActiveFieldId(first.id)
        setOpenFieldIds([first.id])
        setSelectedRoiId(first.rois[0]?.id || null)
      }
      const extras: string[] = []
      if (r.copied_runs) extras.push(`${r.copied_runs} 批历史统计`)
      if (r.copied_outputs) extras.push(`${r.copied_outputs} 项交付结果`)
      if (r.copied_profile) extras.push('Imaris 按钮校准档案')
      const extraText = extras.length > 0 ? `，以及 ${extras.join('、')}` : ''
      await Promise.all([refreshAnalysis('').catch(() => {}), refreshEnvironment().catch(() => {})])
      const warnText =
        r.warnings && r.warnings.length > 0 ? `\n注意：\n- ${r.warnings.join('\n- ')}` : ''
      const msg = `已从旧版目录导入 ${r.field_count} 个视野、${r.roi_count} 个 ROI（复用 ${r.copied_previews} 个预览图${extraText}）。\n来源：${r.imported_from}\n请前往「分析方案」页重新确认通道与阈值。${warnText}`
      if (r.warnings && r.warnings.length > 0) {
        pushLog('WARN', `旧版导入告警：${r.warnings.join('；')}`)
      }
      pushLog('PASS', `已从旧版本目录迁移 ${r.field_count} 个视野 / ${r.roi_count} 个 ROI${extraText}`)
      showToast(`已导入 ${r.field_count} 个视野与 ${r.roi_count} 个 ROI`)
      return msg
    } finally {
      setBusyLabel(null)
    }
  }

  const handleFreezeSelection = async () => {
    await saveNow()
    setBusyLabel('正在核验原图 SHA-256 指纹并冻结选区…')
    try {
      const r = await api.freezeSelection()
      pushLog('PASS', `已冻结 ${r.summary.roi_count} ROI / ${r.summary.field_count} 视野：${r.path}`)
      showToast('交接清单冻结完成')
      return `已生成交接清单：${r.summary.roi_count} 个 ROI / ${r.summary.field_count} 个视野。\n${r.path}`
    } finally {
      setBusyLabel(null)
    }
  }

  const handleOpenExportDir = async () => {
    await api.openExportDir()
    showToast('已打开工具内部 exports 目录')
  }

  const handleExecuteReset = async (opts: ResetOptions) => {
    await saveNow()
    setBusyLabel('正在安全清理工具内部记录与缓存…')
    try {
      const r = await api.maintenanceReset(opts)
      acceptState(r.state, { force: true })
      setDirectories(r.directories?.sources || [])
      setCanRestoreReset(Boolean(r.can_restore ?? r.can_restore_reset))
      if (opts.clearInternalCache) {
        setPreviewVersion((v) => v + 1)
      }
      await refreshResources().catch(() => {})
      const mb = (r.cleared_bytes / (1024 * 1024)).toFixed(1)
      pushLog('WARN', `内部维护清理完成（释放 ${mb} MB / ${r.cleared_files} 缓存文件；原图与成果未动）`)
      showToast(`已安全清理所选内部记录${opts.clearInternalCache ? `（释放 ${mb} MB 缓存）` : ''}，可随时恢复`)
    } finally {
      setBusyLabel(null)
    }
  }

  const handleUndoReset = async () => {
    setBusyLabel('正在恢复上次清空前的内部记录…')
    try {
      const r = await api.maintenanceRestore()
      acceptState(r.state, { force: true })
      setDirectories(r.directories?.sources || [])
      setCanRestoreReset(Boolean(r.can_restore ?? r.can_restore_reset))
      pushLog('PASS', '已从快照恢复目录、视野与 ROI 选区')
      showToast('已恢复上次清空前的目录与选区记录')
    } finally {
      setBusyLabel(null)
    }
  }

  const tabTitles: Record<NavTab, string> = {
    select: '选区工作台',
    data: '数据治理',
    method: '分析方案',
    analysis: '统计指挥台',
  }

  if (bootLoading) {
    return (
      <div className="h-screen w-screen flex flex-col items-center justify-center gap-3 bg-[#090d14] text-slate-200">
        <Loader2 className="w-8 h-8 animate-spin text-indigo-400" />
        <div className="text-[14px] font-medium">正在连接本地 MOAB2 后端服务…</div>
      </div>
    )
  }

  if (bootError || !project) {
    return (
      <div className="h-screen w-screen flex items-center justify-center bg-[#090d14] text-slate-200 p-6">
        <div className="max-w-md w-full p-6 rounded-2xl border border-rose-500/35 bg-[#121620] space-y-3 text-center">
          <AlertTriangle className="w-8 h-8 text-rose-400 mx-auto" />
          <div className="text-[15px] font-semibold">无法连接到本地后端</div>
          <p className="text-[12.5px] text-slate-400">{bootError || '后端返回状态为空'}</p>
          <button
            onClick={() => window.location.reload()}
            className="px-4 h-9 rounded-lg bg-indigo-500 hover:bg-indigo-400 text-white text-[12.5px] font-medium"
          >
            重新加载
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="h-screen w-screen flex overflow-hidden">
      <Sidebar
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        collapsed={sidebarCollapsed}
        onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
        onOpenCommand={() => setCommandOpen(true)}
        onOpenDrawer={setDrawer}
        missingCount={missingCount}
        methodConfirmed={project.method.confirmed}
        isRunning={Boolean(analysis?.running)}
        reviewedCount={reviewedCount}
        totalCount={fields.length}
      />

      <div className="flex-1 flex flex-col min-w-0 min-h-0">
        {backendOffline && (
          <div
            className="px-4 py-2 border-b flex flex-wrap items-center justify-between gap-2 text-[12.5px] font-medium shrink-0"
            style={{
              background: 'var(--danger)',
              borderColor: 'rgba(239,68,68,0.5)',
              color: '#ffffff',
            }}
          >
            <span className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              本地后端服务连接已断开（可能关闭了后台服务进程）。请重新双击工具目录中的【启动选区工具.cmd】恢复连接，恢复前请勿继续画框。
            </span>
            <button
              onClick={() => {
                ;(dirtyRef.current ? saveNow() : refreshState())
                  .then(() => refreshAnalysis())
                  .then(() => {
                    pollFailCountRef.current = 0
                    wasOfflineRef.current = false
                    setBackendOffline(false)
                    showToast('已重新连接本地后端服务')
                  })
                  .catch((err) => {
                    showToast(`重连失败：${err instanceof Error ? err.message : String(err)}`)
                  })
              }}
              className="px-2.5 h-6 rounded bg-white/20 hover:bg-white/30 text-white text-[11.5px] font-semibold shrink-0"
            >
              立即重连检测
            </button>
          </div>
        )}
        {conflictContext && (
          <div
            role="alert"
            data-testid="persistent-conflict-banner"
            className="px-4 py-2 border-b flex flex-wrap items-center justify-between gap-2 text-[12px] font-medium shrink-0"
            style={{
              background: 'var(--warn-soft)',
              borderColor: 'var(--warn)',
              color: 'var(--text-primary)',
            }}
          >
            <span className="flex items-center gap-2 min-w-0">
              <AlertTriangle className="w-4 h-4 shrink-0" style={{ color: 'var(--warn)' }} />
              <span>
                存在未解决的并发保存冲突（已暂停自动保存，本地暂存修改尚未覆盖服务端第{' '}
                {conflictContext.serverState.revision} 版）
              </span>
            </span>
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              <button
                onClick={() => {
                  const ctx = conflictContextRef.current
                  if (!ctx) return
                  const curLocal = projectRef.current ?? ctx.mergedState
                  const freshPreview = reconcileServerState({
                    base: baseProjectRef.current,
                    local: curLocal,
                    server: ctx.serverState,
                    dirty: true,
                    saveInFlight: false,
                    startVersion: editVersionRef.current,
                    currentVersion: editVersionRef.current,
                    force: false,
                  })
                  const detailLines =
                    freshPreview.conflicts.length > 0
                      ? freshPreview.conflicts
                          .slice(0, 6)
                          .map(
                            (c) =>
                              `• ${c.label}\n  本地：${JSON.stringify(c.localValue)}\n  服务端：${JSON.stringify(c.serverValue)}`
                          )
                      : [
                          `• 本地草稿版本：第 ${curLocal.revision} 版\n• 服务端已保存版本：第 ${ctx.serverState.revision} 版`,
                        ]
                  setAlertBox({
                    title: '并发保存冲突待处理（已暂停自动保存）',
                    text: `请选择合并策略或重新载入服务端版本，未处理前后续修改仅暂存在本地：\n\n${detailLines.join('\n')}`,
                  })
                }}
                className="px-2.5 h-6 rounded border text-[11.5px] font-medium hover:bg-[var(--bg-hover)]"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
              >
                查看冲突详情
              </button>
              <button
                onClick={() => {
                  handleResolveConflict('reload_server').catch(handleError)
                }}
                className="px-2.5 h-6 rounded border text-[11.5px] font-medium hover:bg-[var(--bg-hover)]"
                style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
              >
                重新载入服务端版本
              </button>
              {conflictContext.conflicts.length > 0 && (
                <button
                  onClick={() => {
                    handleResolveConflict('merge_keep_server').catch(handleError)
                  }}
                  className="px-2.5 h-6 rounded border text-[11.5px] font-medium hover:bg-[var(--bg-hover)]"
                  style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-strong)' }}
                >
                  采用服务端冲突值并保存
                </button>
              )}
              <button
                onClick={deletedFieldConflict ? exportConflictDraft : () => handleResolveConflict('merge_keep_local').catch(handleError)}
                className="px-2.5 h-6 rounded text-[11.5px] font-semibold text-white"
                style={{ background: 'var(--ok)' }}
              >
                {deletedFieldConflict ? '导出本地草稿' : conflictContext.conflicts.length ? '采用本地值并保存' : '合并双方修改并保存'}
              </button>
            </div>
          </div>
        )}
        {/* Top Header */}
        <header
          className="h-11 px-4 flex items-center justify-between gap-3 border-b shrink-0"
          style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-hairline)' }}
        >
          <div className="flex items-center gap-2 text-[13px] min-w-0">
            <span style={{ color: 'var(--text-muted)' }}>MOAB2 Studio</span>
            <span style={{ color: 'var(--text-muted)' }}>/</span>
            <span className="font-semibold truncate">{tabTitles[activeTab]}</span>
            <span
              title={toolRoot}
              className="hidden md:inline-flex items-center gap-1 ml-1 px-2 py-0.5 rounded-full text-[10.5px] font-mono-num"
              style={{
                background:
                  saveStatus === 'error'
                    ? 'var(--danger-soft)'
                    : saveStatus === 'saving'
                    ? 'var(--warn-soft)'
                    : 'var(--bg-subtle)',
                color:
                  saveStatus === 'error'
                    ? 'var(--danger)'
                    : saveStatus === 'saving'
                    ? 'var(--warn)'
                    : 'var(--text-secondary)',
              }}
            >
              {saveStatus === 'saving'
                ? '正在保存…'
                : saveStatus === 'error'
                ? '保存失败'
                : `已保存 · 第 ${project.revision} 版`}
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {analysis?.running && (
              <button
                onClick={() => setActiveTab('analysis')}
                className="flex items-center gap-1.5 px-2.5 h-7 rounded-full text-[11.5px] font-medium animate-pulse"
                style={{ background: 'var(--accent-soft)', color: 'var(--accent-text)' }}
              >
                <Radio className="w-3.5 h-3.5" />
                批处理运行中
              </button>
            )}
            <button
              onClick={() => setActiveTab('method')}
              className="hidden lg:flex items-center gap-1.5 px-2.5 h-7 rounded-full border text-[11.5px] hover:bg-[var(--bg-hover)]"
              style={{
                background: 'var(--bg-subtle)',
                borderColor: 'var(--border-hairline)',
                color: 'var(--text-secondary)',
              }}
            >
              <CheckCircle2
                className="w-3.5 h-3.5"
                style={{ color: project.method.confirmed ? 'var(--ok)' : 'var(--warn)' }}
              />
              {project.method.confirmed
                ? `方案已锁定 · ${project.method.roles.cell.protein}→${project.method.roles.compartment.protein}→${project.method.roles.target.protein}`
                : '方案待确认'}
            </button>
            <button
              onClick={() => setDrawer('reset')}
              title="清空工具内部记录、目录缓存与选区（不影响原始图像与成果）"
              className="flex items-center gap-1.5 px-2.5 h-7 rounded-lg border text-[12px] font-medium hover:bg-[var(--danger-soft)]"
              style={{ borderColor: 'var(--border-hairline)', color: 'var(--danger)' }}
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span className="hidden sm:inline">清理 / 重置</span>
            </button>
            <button
              onClick={() => setDrawer('export')}
              className="flex items-center gap-1.5 px-2.5 h-7 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)]"
              style={{ borderColor: 'var(--border-hairline)' }}
            >
              <FileDown className="w-3.5 h-3.5" />
              交接清单
            </button>
          </div>
        </header>

        {/* Active Workspace */}
        <main className="flex-1 flex flex-col min-h-0 overflow-hidden">
          {activeTab === 'select' && (
            <SelectWorkspace
              shortcutsBlocked={Boolean(commandOpen || drawer || directoryModalOpen || deletePlan || alertBox)}
              fields={fields}
              groups={project.sample_config.groups}
              method={project.method}
              batchStatuses={batchStatuses}
              deletedBatches={project.deleted_field_batches || []}
              activeFieldId={activeFieldId}
              openFieldIds={openFieldIds}
              onSelectField={handleSelectField}
              onCloseFieldTab={handleCloseFieldTab}
              selectedRoiId={selectedRoiId}
              onSelectRoi={setSelectedRoiId}
              onCreateRoi={handleCreateRoi}
              onCommitRoi={handleCommitRoi}
              onToggleConfirmRoi={handleToggleConfirmRoi}
              onUpdateRoiNote={handleUpdateRoiNote}
              onDeleteRoi={handleDeleteRoi}
              onUndoRoi={handleUndoRoi}
              canUndoRoi={undoStack.some((u) => u.fieldId === activeFieldId)}
              onSetFieldStatus={handleSetFieldStatus}
              onUpdateFieldNote={handleUpdateFieldNote}
              onSaveSampleManual={handleSaveSampleManual}
              onSampleSaveError={handleError}
              onRequestDeleteScope={handleRequestDeleteScope}
              onRestoreLastDeleted={handleRestoreLastDeleted}
              globalZ={project.z_policy?.range || [1, 9]}
              onGlobalZChange={handleGlobalZChange}
              onApplyGlobalZAll={handleApplyGlobalZAll}
              orgMode={project.sample_config.organization_mode || 'hierarchy'}
              onOrgModeChange={(m) => handleOrgModeChange(m).catch(handleError)}
              onOpenDirectories={() => {
                refreshDirectories().catch(() => {})
                setDirectoryModalOpen(true)
              }}
              onPreparePreview={prepareFieldPreview}
              preparingPreview={preparingPreview}
              previewVersion={previewVersion}
              canUndoReset={canRestoreReset}
              onUndoReset={() => handleUndoReset().catch(handleError)}
              onToast={showToast}
            />
          )}

          {activeTab === 'data' && (
            <DataWorkspace
              fields={fields}
              directories={directories}
              sampleConfig={project.sample_config}
              sampleReviewSummary={project.sample_review_summary}
              batchStatuses={batchStatuses}
              activeFieldId={activeFieldId}
              onOrgModeChange={handleOrgModeChange}
              onSaveSampleConfig={handleSaveSampleConfig}
              onSaveSampleManual={handleSaveSampleManual}
              onBatchAssign={handleBatchAssign}
              onPreviewSamples={handlePreviewSamples}
              onApplySamplePreview={handleApplySamplePreview}
              onScanDirectory={handleScanDirectory}
              onRemoveDirectory={handleRemoveDirectory}
              onJumpToField={(id) => {
                handleSelectField(id)
                setActiveTab('select')
              }}
              onOpenDirectories={() => {
                refreshDirectories().catch(() => {})
                setDirectoryModalOpen(true)
              }}
              onOpenDrawer={setDrawer}
              onToast={showToast}
              onError={handleError}
            />
          )}

          {activeTab === 'method' && (
            <MethodWorkspace
              method={project.method}
              methodWarnings={project.method_warnings || []}
              fields={fields}
              isRunning={Boolean(analysis?.running)}
              onSaveMethod={handleSaveMethod}
              onOpenDrawer={setDrawer}
              onError={handleError}
            />
          )}

          {activeTab === 'analysis' && (
            <AnalysisWorkspace
              fields={fields}
              groups={project.sample_config.groups}
              orgMode={project.sample_config.organization_mode}
              method={project.method}
              projectName={project.project_name || ''}
              onProjectNameChange={(name) =>
                mutateProject((draft) => {
                  draft.project_name = name
                })
              }
              supportsRunOutput={supportsRunOutput}
              previewVersion={previewVersion}
              analysis={analysis}
              viewedBatch={viewedBatch}
              switchingBatch={switchingBatch}
              batchLoadError={batchLoadError}
              onViewedBatchChange={(runId) => {
                viewedBatchRef.current = runId
                setViewedBatch(runId)
                setBatchLoadError(null)
                setSwitchingBatch(true)
                refreshAnalysis(runId).catch(handleError)
              }}
              onRetryLoadBatch={() => {
                const target = viewedBatchRef.current
                setBatchLoadError(null)
                setSwitchingBatch(true)
                refreshAnalysis(target).catch(handleError)
              }}
              onStartBatch={handleStartBatch}
              onStopBatch={handleStopBatch}
              onVerifyBatch={handleVerifyBatch}
              onExportExcel={handleExportExcel}
              onExportExcelByMouse={handleExportExcelByMouse}
              onOpenAnalysisOutput={handleOpenAnalysisOutput}
              resourceSample={effectiveResourceSample}
              resourcePolicy={effectiveResourcePolicy}
              ramSeries={ramSeries}
              imarisEnv={imarisEnv}
              onPickImarisPath={handlePickImarisPath}
              onSaveImarisPath={handleSaveImarisPath}
              onRunXtCheck={handleRunXtCheck}
              onRestoreRegistry={handleRestoreRegistry}
              onJumpToField={(id) => {
                handleSelectField(id)
                setActiveTab('select')
              }}
              onOpenDrawer={setDrawer}
              onToast={showToast}
              onError={handleError}
            />
          )}
        </main>

        {/* Global Bottom Collapsible Telemetry & Queue Drawer */}
        <BottomTelemetryDrawer
          logs={logs}
          analysis={analysis}
          imarisEnv={imarisEnv}
          resourceSample={effectiveResourceSample}
          resourcePolicy={effectiveResourcePolicy}
          onStartBatch={() => {
            setActiveTab('analysis')
            handleStartBatch(true, '').catch(handleError)
          }}
          onStopBatch={() => handleStopBatch().catch(handleError)}
        />
      </div>

      {/* Global Overlays */}
      <CommandPalette
        open={commandOpen}
        onClose={() => setCommandOpen(false)}
        fields={fields}
        theme={theme}
        onToggleTheme={() => setTheme((t) => (t === 'light' ? 'dark' : 'light'))}
        onSelectTab={setActiveTab}
        onSelectField={(id) => {
          handleSelectField(id)
          setActiveTab('select')
        }}
        onOpenDrawer={setDrawer}
        onOpenDirectories={() => {
          refreshDirectories().catch(() => {})
          setDirectoryModalOpen(true)
        }}
        onStartBatch={() => {
          setActiveTab('analysis')
          handleStartBatch(true, '').catch(handleError)
        }}
      />

      <SlideDrawer
        drawer={drawer}
        onClose={() => setDrawer(null)}
        resourcesData={resourcesData}
        onSaveResources={handleSaveResources}
        statsForReset={{
          dirCount: directories.length,
          fieldCount: fields.length,
          roiCount: totalRoiCount,
          cacheGb: effectiveResourceSample?.cache_gb ?? 0,
          groupCount: project.sample_config.groups.length,
        }}
        canUndoReset={canRestoreReset}
        onExecuteReset={handleExecuteReset}
        onUndoReset={handleUndoReset}
        onExportReview={handleExportReview}
        onImportReview={handleImportReview}
        onImportLegacyDirectory={handleImportLegacyDirectory}
        onFreezeSelection={handleFreezeSelection}
        onOpenExportDir={handleOpenExportDir}
        onToast={showToast}
        onError={handleError}
      />

      <DirectoryImportModal
        open={directoryModalOpen}
        onClose={() => setDirectoryModalOpen(false)}
        directories={directories}
        groups={project.sample_config.groups}
        onSaveAndScanDirectory={handleSaveAndScanDirectory}
        onScanDirectory={handleScanDirectory}
        onRemoveDirectory={handleRemoveDirectory}
        onImportPaths={handleImportPaths}
        onToast={showToast}
        onError={handleError}
      />

      {/* Delete Fields Confirmation Modal */}
      {deletePlan && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="确认移除视野记录"
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'rgba(6, 9, 15, 0.56)', backdropFilter: 'blur(4px)' }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setDeletePlan(null)
          }}
        >
          <div
            className="w-full max-w-md rounded-2xl border p-5 space-y-3"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-strong)', boxShadow: 'var(--shadow-float)' }}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold">确认移除视野记录</h3>
              <button
                onClick={() => setDeletePlan(null)}
                aria-label="关闭移除确认弹窗"
                title="关闭 (Esc)"
                className="p-1 rounded hover:bg-[var(--bg-hover)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="text-[12.5px] font-medium">{deletePlan.label}</div>
            <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              将移除 <b>{deletePlan.field_count}</b> 个视野、<b>{deletePlan.roi_count}</b> 个选区（其中{' '}
              <b>{deletePlan.kept_count}</b> 个已确认）。磁盘上的原始图像与历史成果不受影响，可随时恢复。
            </p>
            <div
              className="max-h-32 overflow-y-auto p-2.5 rounded-lg border font-mono-num text-[11px] whitespace-pre-wrap"
              style={{ background: 'var(--bg-subtle)', borderColor: 'var(--border-hairline)' }}
            >
              {deletePlan.names.join('\n')}
            </div>
            <div className="flex justify-end gap-2 pt-1">
              <button
                onClick={() => setDeletePlan(null)}
                className="px-3.5 h-8 rounded-lg border text-[12px]"
                style={{ borderColor: 'var(--border-hairline)' }}
              >
                取消
              </button>
              <button
                onClick={handleConfirmDeleteScope}
                className="px-4 h-8 rounded-lg text-[12px] font-semibold text-white"
                style={{ background: 'var(--danger)' }}
              >
                确认移除 ({deletePlan.field_count})
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Alert / Error Modal */}
      {alertBox && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={alertBox.title}
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'rgba(6, 9, 15, 0.56)', backdropFilter: 'blur(4px)' }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) setAlertBox(null)
          }}
        >
          <div
            className="w-full max-w-md rounded-2xl border p-5 space-y-3"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-strong)', boxShadow: 'var(--shadow-float)' }}
          >
            <div className="flex items-center justify-between">
              <h3 className="text-[15px] font-semibold">{alertBox.title}</h3>
              <button
                onClick={() => setAlertBox(null)}
                aria-label="关闭提示弹窗"
                title="关闭 (Esc)"
                className="p-1 rounded hover:bg-[var(--bg-hover)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div
              className="text-[12.5px] whitespace-pre-wrap break-words max-h-64 overflow-y-auto leading-relaxed"
              style={{ color: 'var(--text-secondary)' }}
            >
              {alertBox.text}
            </div>
            <div className="flex flex-wrap justify-end gap-2 pt-1">
              {conflictContext && (
                <>
                  <button
                    onClick={() => {
                      handleResolveConflict('reload_server').catch(handleError)
                    }}
                    className="px-3 h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)]"
                    style={{ borderColor: 'var(--border-hairline)', color: 'var(--text-primary)' }}
                  >
                    重新载入服务端版本
                  </button>
                  {conflictContext.conflicts.length > 0 && (
                    <button
                      onClick={() => {
                        handleResolveConflict('merge_keep_server').catch(handleError)
                      }}
                      className="px-3 h-8 rounded-lg border text-[12px] font-medium hover:bg-[var(--bg-hover)]"
                      style={{ borderColor: 'var(--border-strong)', color: 'var(--text-primary)' }}
                    >
                      采用服务端冲突值并保存
                    </button>
                  )}
                  <button
                    onClick={deletedFieldConflict ? exportConflictDraft : () => handleResolveConflict('merge_keep_local').catch(handleError)}
                    className="px-3.5 h-8 rounded-lg text-[12px] font-medium text-white"
                    style={{ background: 'var(--ok)' }}
                  >
                    {deletedFieldConflict ? '导出本地草稿' : conflictContext.conflicts.length ? '采用本地值并保存' : '合并双方修改并保存'}
                  </button>
                </>
              )}
              <button
                onClick={() => setAlertBox(null)}
                className="px-4 h-8 rounded-lg text-[12px] font-medium text-white"
                style={{ background: 'var(--accent)' }}
              >
                知道了
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Global Busy Job Overlay */}
      {busyLabel && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center"
          style={{ background: 'rgba(6, 9, 15, 0.48)', backdropFilter: 'blur(3px)' }}
        >
          <div
            className="px-5 py-4 rounded-2xl border flex items-center gap-3 text-[13px] font-medium"
            style={{ background: 'var(--bg-surface)', borderColor: 'var(--border-strong)', boxShadow: 'var(--shadow-float)' }}
          >
            <Loader2 className="w-5 h-5 animate-spin text-indigo-500 shrink-0" />
            <span>{busyLabel}</span>
          </div>
        </div>
      )}

      {/* Toast Notification */}
      {toast && (
        <div className="fixed bottom-12 right-5 z-50 pointer-events-none">
          <div
            className="px-4 py-2.5 rounded-xl border text-[12.5px] font-medium flex items-center gap-2"
            style={{
              background: 'var(--bg-surface)',
              borderColor: 'var(--border-strong)',
              boxShadow: 'var(--shadow-float)',
            }}
          >
            <span className="w-2 h-2 rounded-full" style={{ background: 'var(--ok)' }} />
            {toast}
          </div>
        </div>
      )}
    </div>
  )
}
