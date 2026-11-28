import type { BackendField, BackendProject, BackendRoi } from '../types.ts'

export interface AcceptStateDecisionInput {
  dirty: boolean
  saveInFlight: boolean
  startVersion: number
  currentVersion: number
  force: boolean
}

export interface StateMergeConflict {
  path: string
  label: string
  localValue: unknown
  serverValue: unknown
}

export interface ReconcileStateInput {
  base: BackendProject | null
  local: BackendProject | null
  server: BackendProject
  dirty: boolean
  saveInFlight: boolean
  startVersion: number
  currentVersion: number
  force: boolean
}

export interface ReconcileStateResult {
  next: BackendProject
  nextBase: BackendProject
  replaced: boolean
  ignored: boolean
  conflicts: StateMergeConflict[]
  remappedRoiIds: Record<string, Record<string, string>>
  foldedRemoteRoiIds: Record<string, string[]>
}

export interface ApplySaveResponseInput {
  current: BackendProject | null
  base: BackendProject | null
  saved: BackendProject
  versionMatches: boolean
}

export interface ApplySaveResponseResult {
  next: BackendProject
  nextBase: BackendProject
  downgradedIgnored: boolean
}

function sameJson(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

function isPlainRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val)
}

function mergeScalar<T>(ancVal: T, localVal: T, srvVal: T): T {
  return sameJson(localVal, ancVal) ? srvVal : localVal
}

function mergePlainObject<T extends Record<string, unknown>>(
  ancObj: T,
  localObj: T,
  srvObj: T,
  pathPrefix: string,
  labelPrefix: string,
  conflicts: StateMergeConflict[],
  ignoredTimestampKeys: Set<string> = new Set()
): T {
  const keys = new Set([
    ...Object.keys(ancObj || {}),
    ...Object.keys(localObj || {}),
    ...Object.keys(srvObj || {}),
  ])
  const out: Record<string, unknown> = { ...localObj }
  for (const key of keys) {
    const a = ancObj?.[key]
    const l = localObj?.[key]
    const s = srvObj?.[key]
    if (sameJson(l, s)) {
      out[key] = l
      continue
    }
    if (sameJson(l, a)) {
      out[key] = s
      continue
    }
    if (sameJson(s, a)) {
      out[key] = l
      continue
    }
    if (ignoredTimestampKeys.has(key)) {
      out[key] = l
      continue
    }
    if (isPlainRecord(a) && isPlainRecord(l) && isPlainRecord(s)) {
      out[key] = mergePlainObject(
        a,
        l,
        s,
        `${pathPrefix}.${key}`,
        `${labelPrefix} · ${key}`,
        conflicts,
        ignoredTimestampKeys
      )
      continue
    }
    conflicts.push({
      path: `${pathPrefix}.${key}`,
      label: `${labelPrefix} · ${key}`,
      localValue: l,
      serverValue: s,
    })
    out[key] = l
  }
  return out as T
}

const ROI_TIMESTAMP_KEYS = new Set(['updated_at', 'confirmed_at', 'created_at'])

function roiNumericSuffix(id: string): number {
  const m = /^ROI(\d+)$/i.exec(id.trim())
  return m ? parseInt(m[1], 10) : 0
}

function mergeRoisThreeWay(
  fieldId: string,
  fieldName: string,
  ancRois: BackendRoi[],
  localRois: BackendRoi[],
  srvRois: BackendRoi[],
  initialNextNum: number,
  conflicts: StateMergeConflict[]
): { rois: BackendRoi[]; nextRoiNumber: number; remapped: Record<string, string>; foldedRemote: string[] } {
  const ancById = new Map(ancRois.map((r) => [r.id, r]))
  const localById = new Map(localRois.map((r) => [r.id, r]))
  const srvById = new Map(srvRois.map((r) => [r.id, r]))
  const occupiedIds = new Set<string>([
    ...ancRois.map((r) => r.id),
    ...localRois.map((r) => r.id),
    ...srvRois.map((r) => r.id),
  ])
  let maxNum = initialNextNum - 1
  for (const id of occupiedIds) {
    maxNum = Math.max(maxNum, roiNumericSuffix(id))
  }
  const allocateNextId = (): string => {
    let n = Math.max(1, maxNum + 1)
    let cand = `ROI${String(n).padStart(3, '0')}`
    while (occupiedIds.has(cand)) {
      n += 1
      cand = `ROI${String(n).padStart(3, '0')}`
    }
    occupiedIds.add(cand)
    maxNum = n
    return cand
  }

  const merged: BackendRoi[] = []
  const handledSrvIds = new Set<string>()
  const remapped: Record<string, string> = {}
  const foldedRemote: string[] = []

  for (const localRoi of localRois) {
    const srvRoi = srvById.get(localRoi.id)
    const ancRoi = ancById.get(localRoi.id)
    if (!srvRoi) {
      if (ancRoi && sameJson(localRoi, ancRoi)) {
        continue
      }
      merged.push(localRoi)
      continue
    }
    if (!ancRoi) {
      // Both tabs concurrently created a new ROI that was auto-assigned the same ROI### ID.
      handledSrvIds.add(srvRoi.id)
      const sameGeom =
        sameJson(localRoi.roi, srvRoi.roi) &&
        localRoi.decision === srvRoi.decision &&
        (localRoi.note || '') === (srvRoi.note || '')
      if (sameGeom) {
        merged.push(srvRoi)
        foldedRemote.push(srvRoi.id)
      } else {
        merged.push(srvRoi)
        const nextId = allocateNextId()
        remapped[localRoi.id] = nextId
        merged.push({ ...localRoi, id: nextId })
      }
      continue
    }
    handledSrvIds.add(srvRoi.id)
    if (sameJson(localRoi, ancRoi)) {
      merged.push(srvRoi)
    } else if (sameJson(srvRoi, ancRoi) || sameJson(localRoi, srvRoi)) {
      merged.push(localRoi)
    } else {
      const mergedRoi = mergePlainObject(
        ancRoi as unknown as Record<string, unknown>,
        localRoi as unknown as Record<string, unknown>,
        srvRoi as unknown as Record<string, unknown>,
        `fields.${fieldId}.rois.${localRoi.id}`,
        `${fieldName} / ${localRoi.id}`,
        conflicts,
        ROI_TIMESTAMP_KEYS
      ) as unknown as BackendRoi
      merged.push(mergedRoi)
    }
  }
  for (const srvRoi of srvRois) {
    if (handledSrvIds.has(srvRoi.id) || localById.has(srvRoi.id)) continue
    const ancRoi = ancById.get(srvRoi.id)
    if (ancRoi && sameJson(srvRoi, ancRoi)) {
      continue
    }
    merged.push(srvRoi)
  }
  return {
    rois: merged,
    nextRoiNumber: Math.max(initialNextNum, maxNum + 1),
    remapped,
    foldedRemote,
  }
}

/**
 * Determine whether an incoming server project state may replace the client draft wholesale.
 * Returns false whenever unsaved edits exist or occurred while a refresh/mutation was in-flight.
 */
export function shouldAcceptServerState(input: AcceptStateDecisionInput): boolean {
  if (input.force) {
    return true
  }
  if (input.dirty || input.saveInFlight) {
    return false
  }
  return input.startVersion === input.currentVersion
}

/**
 * Merge read-only server-computed metadata into an unsaved client draft without
 * discarding local ROI, status, method, z_policy, project_name, or sample edits.
 */
export function mergeServerMetadataIntoDraft(
  localDraft: BackendProject,
  serverState: BackendProject
): BackendProject {
  const localFieldsById = new Map<string, BackendField>(
    localDraft.fields.map((f) => [f.id, f])
  )
  const serverFieldsById = new Map<string, BackendField>(
    serverState.fields.map((f) => [f.id, f])
  )

  const mergedFields: BackendField[] = localDraft.fields.map((localField) => {
    const srv = serverFieldsById.get(localField.id)
    if (!srv) {
      return localField
    }
    return {
      ...localField,
      preview_ready: srv.preview_ready,
      source_sha256: srv.source_sha256,
      source_size: srv.source_size,
      source_mtime_ns: srv.source_mtime_ns,
      channels: srv.channels,
      size_xyz: srv.size_xyz,
      spacing_xyz_um: srv.spacing_xyz_um,
      sample_review: srv.sample_review,
      sample_parse: srv.sample_parse,
    }
  })

  for (const srvField of serverState.fields) {
    if (!localFieldsById.has(srvField.id)) {
      mergedFields.push(srvField)
    }
  }

  const unchangedSampleCfg =
    JSON.stringify(localDraft.sample_config) === JSON.stringify(serverState.sample_config)

  return {
    ...localDraft,
    revision: Math.max(localDraft.revision, serverState.revision),
    sample_config: unchangedSampleCfg ? serverState.sample_config : localDraft.sample_config,
    fields: mergedFields,
  }
}

/**
 * Reconcile an incoming server snapshot with an uncommitted local draft via a 3-way merge
 * against the common ancestor snapshot, while preventing out-of-order revision downgrades.
 */
export function reconcileServerState(input: ReconcileStateInput): ReconcileStateResult {
  const { base, local, server, dirty, saveInFlight, startVersion, currentVersion, force } = input
  if (!local) {
    return {
      next: server,
      nextBase: server,
      replaced: true,
      ignored: false,
      conflicts: [],
      remappedRoiIds: {},
      foldedRemoteRoiIds: {},
    }
  }
  if (!force && server.revision < local.revision) {
    return {
      next: local,
      nextBase: base ?? local,
      replaced: false,
      ignored: true,
      conflicts: [],
      remappedRoiIds: {},
      foldedRemoteRoiIds: {},
    }
  }
  if (shouldAcceptServerState({ dirty, saveInFlight, startVersion, currentVersion, force })) {
    return {
      next: server,
      nextBase: server,
      replaced: true,
      ignored: false,
      conflicts: [],
      remappedRoiIds: {},
      foldedRemoteRoiIds: {},
    }
  }

  const anc = base ?? local
  const conflicts: StateMergeConflict[] = []
  const remappedRoiIds: Record<string, Record<string, string>> = {}
  const foldedRemoteRoiIds: Record<string, string[]> = {}
  const ancFieldsById = new Map(anc.fields.map((f) => [f.id, f]))
  const localFieldsById = new Map(local.fields.map((f) => [f.id, f]))
  const srvFieldsById = new Map(server.fields.map((f) => [f.id, f]))

  const mergedFields: BackendField[] = []
  for (const localField of local.fields) {
    const srvField = srvFieldsById.get(localField.id)
    const ancField = ancFieldsById.get(localField.id)
    if (!srvField) {
      if (ancField && sameJson(localField, ancField)) {
        continue
      }
      conflicts.push({
        path: `fields.${localField.id}.__deleted__`,
        label: `${localField.name} · 服务端已删除此视野`,
        localValue: localField,
        serverValue: null,
      })
      continue
    }
    const baseNextNum = Math.max(localField.next_roi_number ?? 1, srvField.next_roi_number ?? 1)
    const roiMerge = mergeRoisThreeWay(
      localField.id,
      localField.name,
      ancField?.rois ?? [],
      localField.rois,
      srvField.rois,
      baseNextNum,
      conflicts
    )
    const mergedStatus = ancField
      ? mergeScalar(ancField.status, localField.status, srvField.status)
      : localField.status
    if (
      ancField &&
      !sameJson(localField.status, ancField.status) &&
      !sameJson(srvField.status, ancField.status) &&
      !sameJson(localField.status, srvField.status)
    ) {
      conflicts.push({
        path: `fields.${localField.id}.status`,
        label: `${localField.name} · 视野状态`,
        localValue: localField.status,
        serverValue: srvField.status,
      })
    }
    const mergedNote = ancField
      ? mergeScalar(ancField.review_note, localField.review_note, srvField.review_note)
      : localField.review_note
    if (
      ancField &&
      !sameJson(localField.review_note, ancField.review_note) &&
      !sameJson(srvField.review_note, ancField.review_note) &&
      !sameJson(localField.review_note, srvField.review_note)
    ) {
      conflicts.push({
        path: `fields.${localField.id}.review_note`,
        label: `${localField.name} · 审阅备注`,
        localValue: localField.review_note,
        serverValue: srvField.review_note,
      })
    }
    const mergedSample = ancField
      ? mergePlainObject(
          ancField.sample as unknown as Record<string, unknown>,
          localField.sample as unknown as Record<string, unknown>,
          srvField.sample as unknown as Record<string, unknown>,
          `fields.${localField.id}.sample`,
          `${localField.name} · 样本信息`,
          conflicts
        )
      : localField.sample
    const mergedField: BackendField = {
      ...localField,
      preview_ready: srvField.preview_ready,
      source_sha256: srvField.source_sha256,
      source_size: srvField.source_size,
      source_mtime_ns: srvField.source_mtime_ns,
      channels: srvField.channels,
      size_xyz: srvField.size_xyz,
      spacing_xyz_um: srvField.spacing_xyz_um,
      sample_review: srvField.sample_review,
      sample_parse: srvField.sample_parse,
      status: mergedStatus,
      review_note: mergedNote,
      sample: mergedSample as BackendField['sample'],
      next_roi_number: roiMerge.nextRoiNumber,
      rois: roiMerge.rois,
    }
    if (normalizeMergedFieldStatus(mergedField) !== mergedField.status) {
      conflicts.push({
        path: `fields.${localField.id}.__status_rois__`,
        label: `${localField.name} · 视野状态与 ROI 修改冲突`,
        localValue: { status: localField.status, rois: localField.rois },
        serverValue: { status: srvField.status, rois: srvField.rois },
      })
      mergedField.status = localField.status
      mergedField.rois = localField.rois
    } else {
      if (Object.keys(roiMerge.remapped).length > 0) {
        remappedRoiIds[localField.id] = roiMerge.remapped
      }
      if (roiMerge.foldedRemote.length > 0) {
        foldedRemoteRoiIds[localField.id] = roiMerge.foldedRemote
      }
    }
    mergedFields.push(mergedField)
  }

  for (const srvField of server.fields) {
    if (localFieldsById.has(srvField.id)) continue
    const ancField = ancFieldsById.get(srvField.id)
    if (ancField && sameJson(srvField, ancField)) {
      continue
    }
    mergedFields.push(srvField)
  }

  const mergedProjectName = mergeScalar(anc.project_name, local.project_name, server.project_name)
  if (
    !sameJson(local.project_name, anc.project_name) &&
    !sameJson(server.project_name, anc.project_name) &&
    !sameJson(local.project_name, server.project_name)
  ) {
    conflicts.push({
      path: 'project_name',
      label: '项目名称',
      localValue: local.project_name,
      serverValue: server.project_name,
    })
  }

  const mergedZPolicy = mergePlainObject(
    anc.z_policy as unknown as Record<string, unknown>,
    local.z_policy as unknown as Record<string, unknown>,
    server.z_policy as unknown as Record<string, unknown>,
    'z_policy',
    '全局 Z 策略',
    conflicts
  ) as unknown as BackendProject['z_policy']

  const mergedSampleConfig = mergePlainObject(
    anc.sample_config as unknown as Record<string, unknown>,
    local.sample_config as unknown as Record<string, unknown>,
    server.sample_config as unknown as Record<string, unknown>,
    'sample_config',
    '分组规则',
    conflicts
  ) as unknown as BackendProject['sample_config']

  const mergedMethod = mergePlainObject(
    anc.method as unknown as Record<string, unknown>,
    local.method as unknown as Record<string, unknown>,
    server.method as unknown as Record<string, unknown>,
    'method',
    '分析方案',
    conflicts
  ) as unknown as BackendProject['method']

  // Do not silently advance revision over unresolved same-attribute conflicts so autosave
  // cannot overwrite remote edits without explicit user awareness/resolution.
  const nextRevision =
    conflicts.length > 0 ? local.revision : Math.max(local.revision, server.revision)

  const next: BackendProject = {
    ...local,
    revision: nextRevision,
    project_name: mergedProjectName,
    z_policy: mergedZPolicy,
    sample_config: mergedSampleConfig,
    method: mergedMethod,
    deleted_field_batches: mergeScalar(
      anc.deleted_field_batches,
      local.deleted_field_batches,
      server.deleted_field_batches
    ),
    fields: mergedFields,
  }

  return {
    next,
    nextBase: conflicts.length > 0 ? (base ?? local) : server,
    replaced: false,
    ignored: false,
    conflicts,
    remappedRoiIds,
    foldedRemoteRoiIds,
  }
}

/**
 * Reconcile a delayed POST /api/save response so older committed snapshots never
 * revert a newer revision already accepted via GET /api/state.
 */
export function applySaveResponse(input: ApplySaveResponseInput): ApplySaveResponseResult {
  const { current, base, saved, versionMatches } = input
  if (current && saved.revision < current.revision) {
    const nextBase = base && base.revision >= current.revision ? base : current
    return { next: current, nextBase, downgradedIgnored: true }
  }
  const nextBase = base && base.revision > saved.revision ? base : saved
  if (versionMatches) {
    return { next: saved, nextBase, downgradedIgnored: false }
  }
  if (!current) {
    return { next: saved, nextBase, downgradedIgnored: false }
  }
  return {
    next: {
      ...current,
      revision: Math.max(current.revision, saved.revision),
    },
    nextBase,
    downgradedIgnored: false,
  }
}

export type RoiUndoEntry =
  | {
      kind: 'create'
      fieldId: string
      roiId: string
      createdRoi: BackendRoi
      prevStatus: BackendField['status']
      remoteShared?: boolean
    }
  | {
      kind: 'modify'
      fieldId: string
      roiId: string
      beforeRoi: BackendRoi
      afterRoi: BackendRoi
      prevStatus: BackendField['status']
    }
  | {
      kind: 'delete'
      fieldId: string
      roiId: string
      deletedRoi: BackendRoi
      prevIndex: number
      prevStatus: BackendField['status']
    }

export interface ApplyFieldUndoResult {
  nextField: BackendField
  applied: boolean
  ambiguous: boolean
  message: string
  selectedRoiId?: string | null
}

/**
 * Update recorded undo entries when concurrent ROI creation remaps or folds a local ROI ID (e.g. ROI001 -> ROI002).
 */
export function remapUndoStack(
  stack: RoiUndoEntry[],
  remappedRoiIds: Record<string, Record<string, string>>,
  foldedRemoteRoiIds: Record<string, string[]> = {}
): RoiUndoEntry[] {
  const hasRemap = Boolean(remappedRoiIds && Object.keys(remappedRoiIds).length > 0)
  const hasFolded = Boolean(foldedRemoteRoiIds && Object.keys(foldedRemoteRoiIds).length > 0)
  if (!hasRemap && !hasFolded) {
    return stack
  }
  return stack.map((entry) => {
    const isFolded =
      entry.kind === 'create' && Boolean(foldedRemoteRoiIds[entry.fieldId]?.includes(entry.roiId))
    const fieldMap = remappedRoiIds?.[entry.fieldId]
    const nextId = fieldMap?.[entry.roiId]
    if (!nextId) {
      if (isFolded && entry.kind === 'create') {
        return { ...entry, remoteShared: true }
      }
      return entry
    }
    if (entry.kind === 'create') {
      return {
        ...entry,
        roiId: nextId,
        createdRoi: { ...entry.createdRoi, id: nextId },
        ...(isFolded ? { remoteShared: true } : {}),
      }
    }
    if (entry.kind === 'modify') {
      return {
        ...entry,
        roiId: nextId,
        beforeRoi: { ...entry.beforeRoi, id: nextId },
        afterRoi: { ...entry.afterRoi, id: nextId },
      }
    }
    return {
      ...entry,
      roiId: nextId,
      deletedRoi: { ...entry.deletedRoi, id: nextId },
    }
  })
}

function allocateNextRoiIdForField(field: BackendField): { id: string; nextRoiNumber: number } {
  const occupied = new Set(field.rois.map((r) => r.id))
  let maxNum = Math.max(0, (field.next_roi_number || 1) - 1)
  for (const id of occupied) {
    maxNum = Math.max(maxNum, roiNumericSuffix(id))
  }
  let n = Math.max(1, maxNum + 1)
  let cand = `ROI${String(n).padStart(3, '0')}`
  while (occupied.has(cand)) {
    n += 1
    cand = `ROI${String(n).padStart(3, '0')}`
  }
  return { id: cand, nextRoiNumber: Math.max(field.next_roi_number || 1, n + 1) }
}

/**
 * Apply an operation-scoped local undo to a single field without clobbering concurrent remote ROIs.
 * If coordinate or identity ambiguity is detected, preserves both sides' drafts and reports ambiguity.
 */
export function applyFieldUndo(field: BackendField, entry: RoiUndoEntry): ApplyFieldUndoResult {
  if (entry.kind === 'create') {
    if (entry.remoteShared) {
      return {
        nextField: field,
        applied: false,
        ambiguous: true,
        message: '该选区坐标已由其他会话独立保存，为防止误删远端记录已保留该选区，请核对后手动处理',
      }
    }
    const byId = field.rois.find((r) => r.id === entry.roiId)
    const createdAtMismatch = Boolean(
      byId &&
        entry.createdRoi.created_at &&
        byId.created_at &&
        byId.created_at !== entry.createdRoi.created_at
    )
    if (createdAtMismatch) {
      return {
        nextField: field,
        applied: false,
        ambiguous: true,
        message: '该选区由其他会话独立创建（创建时间与本地记录不一致），为防止误删远端记录已保留该选区，请核对后手动处理',
      }
    }
    let targetRoi: BackendRoi | undefined
    if (
      byId &&
      sameJson(byId.roi, entry.createdRoi.roi) &&
      (byId.note || '') === (entry.createdRoi.note || '')
    ) {
      targetRoi = byId
    } else {
      const exactMatches = field.rois.filter(
        (r) =>
          sameJson(r.roi, entry.createdRoi.roi) &&
          (r.note || '') === (entry.createdRoi.note || '') &&
          (!entry.createdRoi.created_at || !r.created_at || r.created_at === entry.createdRoi.created_at)
      )
      if (exactMatches.length === 1) {
        targetRoi = exactMatches[0]
      } else if (byId || exactMatches.length > 1) {
        return {
          nextField: field,
          applied: false,
          ambiguous: true,
          message: '检测到该选区存在并发修改或身份歧义，已保留双方选区草稿，请核对后手动处理',
        }
      } else {
        return {
          nextField: field,
          applied: false,
          ambiguous: false,
          message: '待撤销的选区已不存在，已保留其余选区',
        }
      }
    }

    const nextRois = field.rois.filter((r) => r.id !== targetRoi.id)
    let nextStatus = field.status
    if (nextRois.length === 0) {
      nextStatus = entry.prevStatus === 'selected' ? 'unreviewed' : entry.prevStatus
    } else if (nextRois.some((r) => r.decision === 'keep')) {
      nextStatus = 'selected'
    }
    return {
      nextField: {
        ...field,
        rois: nextRois,
        status: nextStatus,
      },
      applied: true,
      ambiguous: false,
      message: '已撤销上次选区修改',
      selectedRoiId: nextRois[nextRois.length - 1]?.id ?? null,
    }
  }

  if (entry.kind === 'modify') {
    const idx = field.rois.findIndex((r) => r.id === entry.roiId)
    if (idx < 0) {
      return {
        nextField: field,
        applied: false,
        ambiguous: true,
        message: '待撤销的选区已被并发修改或重命名，已保留当前选区草稿，请核对后处理',
      }
    }
    const currentRoi = field.rois[idx]
    const changedCoords = !sameJson(entry.beforeRoi.roi, entry.afterRoi.roi)
    const changedDecision = entry.beforeRoi.decision !== entry.afterRoi.decision
    const changedNote = (entry.beforeRoi.note || '') !== (entry.afterRoi.note || '')

    if (
      (changedCoords && !sameJson(currentRoi.roi, entry.afterRoi.roi)) ||
      (changedDecision && currentRoi.decision !== entry.afterRoi.decision) ||
      (changedNote && (currentRoi.note || '') !== (entry.afterRoi.note || ''))
    ) {
      // Preserve both the remote modified ROI and the local pre-edit draft if coordinates diverged
      if (changedCoords && !sameJson(currentRoi.roi, entry.beforeRoi.roi)) {
        const alreadyHasDraft = field.rois.some((r) => sameJson(r.roi, entry.beforeRoi.roi))
        if (!alreadyHasDraft) {
          const alloc = allocateNextRoiIdForField(field)
          const preservedDraft: BackendRoi = {
            ...entry.beforeRoi,
            id: alloc.id,
            decision: 'pending',
          }
          return {
            nextField: {
              ...field,
              next_roi_number: alloc.nextRoiNumber,
              rois: [...field.rois, preservedDraft],
            },
            applied: false,
            ambiguous: true,
            message: `检测到 ${entry.roiId} 已被并发修改，已保留远端选区并将本地原坐标另存为待确认草稿 ${alloc.id}`,
            selectedRoiId: alloc.id,
          }
        }
      }
      return {
        nextField: field,
        applied: false,
        ambiguous: true,
        message: `检测到 ${entry.roiId} 存在并发属性变更，已保留当前双方草稿，请核对后处理`,
      }
    }

    const restoredRoi: BackendRoi = {
      ...currentRoi,
      ...(changedCoords
        ? {
            roi: [...entry.beforeRoi.roi] as [number, number, number, number, number, number],
            z_confirmed: entry.beforeRoi.z_confirmed,
            z_source: entry.beforeRoi.z_source,
          }
        : {}),
      ...(changedDecision
        ? {
            decision: entry.beforeRoi.decision,
            confirmed_at: entry.beforeRoi.confirmed_at,
            confirmation_source: entry.beforeRoi.confirmation_source,
          }
        : {}),
      ...(changedNote ? { note: entry.beforeRoi.note } : {}),
      updated_at: new Date().toISOString(),
    }
    const nextRois = field.rois.map((r, i) => (i === idx ? restoredRoi : r))
    const nextStatus = nextRois.some((r) => r.decision === 'keep')
      ? 'selected'
      : entry.prevStatus
    return {
      nextField: {
        ...field,
        rois: nextRois,
        status: nextStatus,
      },
      applied: true,
      ambiguous: false,
      message: '已撤销上次选区修改',
      selectedRoiId: restoredRoi.id,
    }
  }

  // entry.kind === 'delete'
  const existing = field.rois.find((r) => r.id === entry.deletedRoi.id)
  if (existing) {
    if (sameJson(existing.roi, entry.deletedRoi.roi)) {
      return {
        nextField: field,
        applied: true,
        ambiguous: false,
        message: '已撤销上次选区修改',
        selectedRoiId: existing.id,
      }
    }
    const alloc = allocateNextRoiIdForField(field)
    const restoredWithNewId: BackendRoi = {
      ...entry.deletedRoi,
      id: alloc.id,
    }
    const nextRois = [...field.rois, restoredWithNewId]
    return {
      nextField: {
        ...field,
        next_roi_number: alloc.nextRoiNumber,
        rois: nextRois,
        status: nextRois.some((r) => r.decision === 'keep') ? 'selected' : field.status,
      },
      applied: true,
      ambiguous: true,
      message: `原编号 ${entry.deletedRoi.id} 已被并发新选区占用，已将恢复的选区重编为 ${alloc.id} 并保留双方草稿`,
      selectedRoiId: alloc.id,
    }
  }

  const insertAt = Math.min(Math.max(0, entry.prevIndex), field.rois.length)
  const nextRois = [
    ...field.rois.slice(0, insertAt),
    { ...entry.deletedRoi, roi: [...entry.deletedRoi.roi] as [number, number, number, number, number, number] },
    ...field.rois.slice(insertAt),
  ]
  const nextStatus = nextRois.some((r) => r.decision === 'keep') ? 'selected' : entry.prevStatus
  return {
    nextField: {
      ...field,
      rois: nextRois,
      status: nextStatus,
    },
    applied: true,
    ambiguous: false,
    message: '已撤销上次选区修改',
    selectedRoiId: entry.deletedRoi.id,
  }
}

/**
 * Resolve a merged project snapshot by choosing either local or server values for
 * same-leaf conflicts, and advancing revision to the authoritative server revision.
 */
function normalizeMergedFieldStatus(field: BackendField): BackendField['status'] {
  if (field.rois.some((roi) => roi.decision === 'keep')) return 'selected'
  if (field.rois.length && (field.status === 'empty' || field.status === 'excluded')) return 'unreviewed'
  return field.status
}

export function hasDeletedFieldConflict(conflicts: StateMergeConflict[]): boolean {
  return conflicts.some((conflict) => conflict.path.endsWith('.__deleted__'))
}

export function resolveMergedProjectConflicts(
  merged: BackendProject,
  server: BackendProject,
  choice: 'keep_local' | 'keep_server',
  conflicts: StateMergeConflict[] = []
): BackendProject {
  const out: BackendProject = JSON.parse(JSON.stringify(merged))
  out.revision = Math.max(out.revision, server.revision)
  if (choice === 'keep_local') {
    if (hasDeletedFieldConflict(conflicts)) {
      throw new Error('服务端已删除此视野。请先导出本地草稿，或恢复视野后再保存。')
    }
    out.fields.forEach((field) => { field.status = normalizeMergedFieldStatus(field) })
    return out
  }
  if (conflicts.length === 0) {
    return JSON.parse(JSON.stringify(server))
  }
  for (const c of conflicts) {
    const parts = c.path.split('.')
    if (parts[0] === 'project_name') {
      out.project_name = c.serverValue as string
    } else if (parts[0] === 'fields' && parts.length >= 3) {
      const field = out.fields.find((f) => f.id === parts[1])
      if (!field) continue
      if (parts[2] === '__status_rois__') {
        const srvField = server.fields.find((candidate) => candidate.id === parts[1])
        if (srvField) {
          field.status = srvField.status
          field.rois = JSON.parse(JSON.stringify(srvField.rois))
        }
      } else if (parts[2] === 'status') {
        field.status = c.serverValue as BackendField['status']
      } else if (parts[2] === 'review_note') {
        field.review_note = c.serverValue as string
      } else if (parts[2] === 'sample' && parts.length >= 4) {
        ;(field.sample as unknown as Record<string, unknown>)[parts[3]] = c.serverValue
      } else if (parts[2] === 'rois' && parts.length >= 5) {
        const roi = field.rois.find((r) => r.id === parts[3])
        if (roi) {
          ;(roi as unknown as Record<string, unknown>)[parts[4]] = c.serverValue
        }
      }
    } else if (parts.length >= 2) {
      let cur: Record<string, unknown> = out as unknown as Record<string, unknown>
      for (let i = 0; i < parts.length - 1; i++) {
        const k = parts[i]
        if (isPlainRecord(cur[k])) {
          cur = cur[k] as Record<string, unknown>
        }
      }
      cur[parts[parts.length - 1]] = c.serverValue
    }
  }
  out.fields.forEach((field) => { field.status = normalizeMergedFieldStatus(field) })
  return out
}
