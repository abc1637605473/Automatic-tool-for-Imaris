import type { BackendAnalysisStatus } from '../types.ts'

export interface RepairRequest {
  skipCompleted: boolean
  outputDir: string
  repair: true
  runId: string
}

export interface VerifyRequest {
  runId: string
}

/**
 * Determine whether the currently loaded and displayed analysis panel matches the
 * selected viewedBatch (and has no failed batch-switch state).
 */
export function isDisplayedBatchAligned(
  analysis: BackendAnalysisStatus | null | undefined,
  viewedBatch: string,
  switchingBatch = false,
  batchLoadError: string | null = null
): boolean {
  if (switchingBatch || batchLoadError) {
    return false
  }
  const viewed = (viewedBatch || '').trim()
  const latest = analysis?.latest
  if (!latest?.id) {
    return false
  }
  if (viewed && latest.id !== viewed) {
    return false
  }
  return true
}

/**
 * Bind an explicit deep-verification action strictly to the currently displayed and
 * loaded batch. Returns null when a historical batch switch is in flight or failed.
 */
export function buildVerifyRequest(
  analysis: BackendAnalysisStatus | null | undefined,
  viewedBatch: string,
  switchingBatch = false,
  batchLoadError: string | null = null
): VerifyRequest | null {
  if (!isDisplayedBatchAligned(analysis, viewedBatch, switchingBatch, batchLoadError)) {
    return null
  }
  const viewed = (viewedBatch || '').trim()
  const runId = (viewed || analysis?.latest?.id || '').trim()
  if (!runId) {
    return null
  }
  return { runId }
}

/**
 * Bind a repair action strictly to the active run_id (either the viewed historical/custom
 * batch or analysis.latest.id) and its recorded output_dir, ignoring any unrelated
 * text inside the new-batch outputDir input box.
 */
export function buildRepairRequest(
  analysis: BackendAnalysisStatus | null | undefined,
  viewedBatch: string,
  skipCompleted: boolean,
  switchingBatch = false,
  batchLoadError: string | null = null
): RepairRequest | null {
  if (!isDisplayedBatchAligned(analysis, viewedBatch, switchingBatch, batchLoadError)) {
    return null
  }
  const viewed = (viewedBatch || '').trim()
  const latest = analysis?.latest
  const runId = (viewed || latest?.id || '').trim()
  if (!runId) {
    return null
  }
  const histMatch = (analysis?.history || []).find((h) => h.id === runId)
  let outputDir = ''
  if (latest && latest.id === runId) {
    outputDir = latest.output_dir || ''
  } else if (histMatch) {
    outputDir = histMatch.output_dir || ''
  } else if (!viewed && latest) {
    outputDir = latest.output_dir || ''
  }
  return {
    skipCompleted,
    outputDir,
    repair: true,
    runId,
  }
}

/**
 * Guard /api/analysis responses against monotonic request ordering and view switching
 * between historical batches and the current latest view.
 */
export function shouldApplyAnalysisResponse(
  reqSeq: number,
  latestSeq: number,
  requestedRun: string,
  activeViewedBatch: string
): boolean {
  if (reqSeq !== latestSeq) {
    return false
  }
  return (requestedRun || '') === (activeViewedBatch || '')
}
