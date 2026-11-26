import type {
  BackendAnalysisStatus,
  BackendCalEditResult,
  BackendCalStartResult,
  BackendDeletePreviewPlan,
  BackendDirectoriesConfig,
  BackendDirectory,
  BackendEnvironmentStatus,
  BackendProject,
  BackendResourcePolicy,
  BackendResourcesResponse,
  BackendSample,
  BackendSampleConfig,
  BackendSamplePreviewResponse,
  BackendScanReport,
  BackendStateResponse,
  ResetOptions,
} from '../types'

const sleep = (ms: number, signal?: AbortSignal) =>
  new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('任务已取消', 'AbortError'))
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      reject(new DOMException('任务已取消', 'AbortError'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })

function extractErrorMessage(data: unknown): string | null {
  if (data && typeof data === 'object' && 'error' in data) {
    const val = (data as { error?: unknown }).error
    if (typeof val === 'string' && val.trim()) return val
  }
  return null
}

export async function request<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal
): Promise<T> {
  const res = await fetch(
    path,
    body === undefined
      ? { method: 'GET', signal }
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
          signal,
        }
  )
  let data: unknown = null
  try {
    data = await res.json()
  } catch {
    throw new Error(`服务器返回了非 JSON 响应 (${res.status})`)
  }
  if (!res.ok) {
    throw new Error(extractErrorMessage(data) || `请求失败 (${res.status})`)
  }
  return data as T
}

export interface RunJobOptions {
  timeoutMs?: number
  signal?: AbortSignal
}

export async function runJob<T>(
  endpoint: string,
  body: unknown = {},
  options: RunJobOptions = {}
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? 180_000
  const startedAt = Date.now()
  const started = await request<{ job: string }>(endpoint, body, options.signal)
  while (true) {
    if (options.signal?.aborted) {
      throw new DOMException('任务已取消', 'AbortError')
    }
    if (Date.now() - startedAt > timeoutMs) {
      throw new Error(`后台任务响应超时（>${Math.round(timeoutMs / 1000)} 秒），请检查本地服务日志`)
    }
    const j = await request<{ status: 'working' | 'done' | 'error'; result?: T; error?: string }>(
      `/api/jobs?id=${encodeURIComponent(started.job)}`,
      undefined,
      options.signal
    )
    if (j.status === 'done') return j.result as T
    if (j.status === 'error') throw new Error(j.error || '后台任务执行失败')
    await sleep(300, options.signal)
  }
}

export const api = {
  // Core state & save
  getState: () => request<BackendStateResponse>('/api/state'),
  saveState: (project: BackendProject) =>
    request<{ state: BackendProject; running_batch_notice?: string }>('/api/save', project),
  confirmMethod: (revision: number, acknowledgeTemplateDefaults = false) =>
    request<{ state: BackendProject }>('/api/confirm-method', {
      revision,
      acknowledge_template_defaults: acknowledgeTemplateDefaults,
    }),

  // Preview preparation
  preparePreview: (fieldId: string, options?: RunJobOptions) =>
    runJob<{ field: string }>('/api/prepare', { id: fieldId }, options),

  // Directories & direct file import
  getDirectories: () => request<BackendDirectoriesConfig>('/api/directories'),
  pickDirectory: () => request<{ cancelled?: boolean; path?: string }>('/api/directories/pick', {}),
  saveDirectory: (payload: {
    path: string
    recursive: boolean
    formats: string[]
    group: string
    group_mode: 'subfolder' | 'manual'
  }) => request<BackendDirectory>('/api/directories/save', payload),
  scanDirectory: (id: string, options?: RunJobOptions) =>
    runJob<BackendScanReport>('/api/directories/scan', { id }, options),
  removeDirectory: (id: string) =>
    request<{ sources: BackendDirectory[] }>('/api/directories/remove', { id }),
  pickFiles: (formats?: string[]) =>
    request<{ cancelled?: boolean; paths?: string[] }>('/api/files/pick', { formats }),
  addPaths: (paths: string, options?: RunJobOptions) =>
    runJob<{ fields: number }>('/api/add', { paths }, options),

  // Sample classification & review
  saveSampleConfig: (config: BackendSampleConfig, revision: number) =>
    request<{ state: BackendProject }>('/api/samples/config', { config, revision }),
  manualSample: (id: string, sample: BackendSample, primary: boolean, revision: number) =>
    request<{ state: BackendProject }>('/api/samples/manual', { id, sample, primary, revision }),
  batchAssignSamples: (
    payload: {
      ids: string[]
      group: string
      mouse_id: string
      section_id: string
      auto_field_id: boolean
    },
    revision: number
  ) => request<{ state: BackendProject }>('/api/samples/batch-assign', { ...payload, revision }),
  previewSamples: (payload: {
    revision: number
    scope: 'pending' | 'current' | 'all'
    id?: string | null
    group?: string
  }) => request<BackendSamplePreviewResponse>('/api/samples/preview', payload),
  applySamplePreview: (preview_id: string, ids: string[], revision: number) =>
    request<{ state: BackendProject }>('/api/samples/apply', { preview_id, ids, revision }),

  // Field deletion & restore
  deleteFieldsPreview: (scope: 'field' | 'section' | 'mouse', id: string, revision: number) =>
    request<BackendDeletePreviewPlan>('/api/fields/delete-preview', { scope, id, revision }),
  deleteFields: (plan: BackendDeletePreviewPlan) =>
    request<{ removed: number; state: BackendProject }>('/api/fields/delete', plan),
  restoreFields: (batch_id: string, revision: number) =>
    request<{ restored: number; state: BackendProject }>('/api/fields/restore', { batch_id, revision }),

  // Analysis & batch control
  getAnalysis: (run?: string) =>
    request<BackendAnalysisStatus>('/api/analysis' + (run ? `?run=${encodeURIComponent(run)}` : '')),
  verifyAnalysis: (run?: string) =>
    request<{
      verified: boolean
      needs_repair: boolean
      run_id: string
      repairable?: boolean
      delivery_only?: boolean
      recovered_statistics?: boolean
      recovered_delivery?: boolean
      error?: string
    }>('/api/analysis/verify', run ? { run } : {}),
  startAnalysis: (skip_completed: boolean, output_dir: string, repair = false, run_id?: string) =>
    request<{
      started?: boolean
      reused_complete?: boolean
      recovered_delivery?: boolean
      already_running?: boolean
      run_dir?: string
    }>('/api/analysis/start', {
      skip_completed,
      output_dir,
      repair,
      ...(run_id ? { run_id } : {}),
    }),
  stopAnalysis: () => request<{ requested: boolean }>('/api/analysis/stop', {}),
  exportExcel: (run: string | null, options?: RunJobOptions) =>
    runJob<{ path: string }>('/api/analysis/excel', { run }, options),
  exportExcelByMouse: (run: string | null, options?: RunJobOptions) =>
    runJob<{ directory: string; files: string[] }>('/api/analysis/excel-by-mouse', { run }, options),
  openAnalysisOutput: (run: string | null) =>
    request<{ path: string }>('/api/analysis/open', { run }),

  // Environment & Calibration
  getEnvironment: () => request<BackendEnvironmentStatus>('/api/environment'),
  pickImarisPath: () =>
    request<{ cancelled?: boolean; path?: string; imaris_install?: string }>(
      '/api/environment/pick-imaris',
      {}
    ),
  setImarisPath: (path: string) =>
    request<{ imaris_install: string }>('/api/environment/imaris-path', { path }),
  runXtCheck: (options?: RunJobOptions) =>
    runJob<{ xt_ok: boolean; version: string; imaris_install: string }>(
      '/api/environment/xt-check',
      {},
      options
    ),
  calibrateStart: (options?: RunJobOptions) =>
    runJob<BackendCalStartResult>('/api/environment/calibrate-start', {}, options),
  calibrateEdit: (x: number, y: number, signal?: AbortSignal) =>
    request<BackendCalEditResult>('/api/environment/calibrate-edit', { x, y }, signal),
  calibrateUnify: (x: number, y: number, options?: RunJobOptions) =>
    runJob<{ calibrated: boolean; passed: boolean }>('/api/environment/calibrate-unify', { x, y }, options),
  restoreRegistry: () => request<{ restored: boolean; message: string }>('/api/environment/restore-registry', {}),

  // Resources
  getResources: () => request<BackendResourcesResponse>('/api/resources'),
  saveResources: (policy: Partial<BackendResourcePolicy>) =>
    request<{ policy: BackendResourcePolicy }>('/api/resources', policy),

  // Export / Import / Freeze / Open exports dir
  exportReview: () => request<{ path: string }>('/api/export', {}),
  importReview: (obj: unknown) => request<{ state: BackendProject }>('/api/import', obj),
  freezeSelection: (options?: RunJobOptions) =>
    runJob<{ path: string; summary: { roi_count: number; field_count: number } }>('/api/freeze', {}, options),
  openExportDir: () => request<{ path: string }>('/api/open-output', {}),

  // Safe Internal Maintenance (never touches raw images, outputs/, or data/runs/)
  maintenanceReset: (opts: ResetOptions) =>
    request<{
      state: BackendProject
      directories: BackendDirectoriesConfig
      cleared_bytes: number
      cleared_files: number
      can_restore?: boolean
      can_restore_reset?: boolean
    }>('/api/maintenance/reset', {
      clear_directories_and_fields: opts.clearDirectoriesAndFields,
      clear_rois_only: opts.clearRoisOnly,
      clear_internal_cache: opts.clearInternalCache,
      reset_groups_and_rules: opts.resetGroupsAndRules,
    }),
  maintenanceRestore: () =>
    request<{
      state: BackendProject
      directories: BackendDirectoriesConfig
      can_restore?: boolean
      can_restore_reset?: boolean
    }>('/api/maintenance/restore', {}),
  pickLegacyDirectory: () =>
    request<{ cancelled: boolean; path?: string }>('/api/maintenance/pick-legacy-dir', {}),
  importLegacyDirectory: (path: string) =>
    request<{
      state: BackendProject
      directories: BackendDirectoriesConfig
      imported_from: string
      field_count: number
      roi_count: number
      copied_previews: number
      copied_runs?: number
      copied_outputs?: number
      copied_profile?: boolean
      warnings?: string[]
      can_restore?: boolean
      can_restore_reset?: boolean
    }>('/api/maintenance/import-legacy-dir', { path }),
}
