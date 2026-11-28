import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import type { BackendField, BackendProject } from '../src/types.ts'
import {
  applyFieldUndo,
  applySaveResponse,
  mergeServerMetadataIntoDraft,
  reconcileServerState,
  remapUndoStack,
  resolveMergedProjectConflicts,
  shouldAcceptServerState,
  type RoiUndoEntry,
} from '../src/utils/stateSync.ts'

function makeField(id: string, overrides: Partial<BackendField> = {}): BackendField {
  return {
    id,
    name: `${id}.oib`,
    path: `C:/data/${id}.oib`,
    format: 'OIB',
    size_xyz: [512, 512, 9],
    spacing_xyz_um: [0.2, 0.2, 1.0],
    channels: ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
    sample: { group: 'E2', mouse_id: 'F-1', section_id: '1', field_id: id },
    status: 'selected',
    review_note: '',
    rois: [
      {
        id: 'ROI001',
        roi: [10, 50, 10, 50, 1, 9],
        z_confirmed: true,
        z_source: 'global',
        decision: 'keep',
        note: '',
      },
    ],
    next_roi_number: 2,
    preview_ready: false,
    ...overrides,
  }
}

function makeProject(overrides: Partial<BackendProject> = {}): BackendProject {
  return {
    schema: 'v1',
    coordinate_system: 'source_voxels_1based_inclusive_xyz',
    revision: 5,
    project_name: 'LocalDraft',
    z_policy: { mode: 'global', range: [1, 9] },
    sample_config: {
      groups: ['E2'],
      separator: '-',
      mouse_parts: 1,
      group_in_name: false,
      mouse_allowlist: [],
      section_max: null,
      field_max: null,
      organization_mode: 'hierarchy',
    },
    method: {
      smooth_um: 0.2,
      selection_rule: '',
      parameter_note: '',
      automatic_threshold: false,
      background_subtraction: false,
      split_touching_objects: false,
      interpretation: 'test',
      confirmed: true,
      roles: {
        target: { protein: 'MOAB2', channel: 2, threshold: 1481 },
        cell: { protein: 'IBA1', channel: 3, threshold: 1200 },
        compartment: { protein: 'CD68', channel: 4, threshold: 1881 },
      },
    },
    fields: [makeField('f1')],
    ...overrides,
  }
}

describe('stateSync (R-5 in-flight refresh race protection)', () => {
  it('refuses wholesale server overwrite while dirty, saving, or when editVersion advanced during fetch', () => {
    assert.equal(
      shouldAcceptServerState({ dirty: true, saveInFlight: false, startVersion: 3, currentVersion: 3, force: false }),
      false
    )
    assert.equal(
      shouldAcceptServerState({ dirty: false, saveInFlight: true, startVersion: 3, currentVersion: 3, force: false }),
      false
    )
    assert.equal(
      shouldAcceptServerState({ dirty: false, saveInFlight: false, startVersion: 3, currentVersion: 4, force: false }),
      false
    )
    assert.equal(
      shouldAcceptServerState({ dirty: false, saveInFlight: false, startVersion: 4, currentVersion: 4, force: false }),
      true
    )
    assert.equal(
      shouldAcceptServerState({ dirty: true, saveInFlight: true, startVersion: 1, currentVersion: 9, force: true }),
      true
    )
  })

  it('merges read-only preview_ready & new fields without clobbering unsaved ROI/project edits', () => {
    const localDraft = makeProject({
      revision: 5,
      project_name: 'EditedLocally',
      fields: [
        makeField('f1', {
          preview_ready: false,
          rois: [
            { id: 'ROI001', roi: [10, 50, 10, 50, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
            { id: 'ROI002', roi: [60, 90, 60, 90, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
          ],
          next_roi_number: 3,
        }),
      ],
    })
    const serverState = makeProject({
      revision: 6,
      project_name: 'StaleServerName',
      fields: [
        makeField('f1', {
          preview_ready: true,
          source_sha256: 'abc123',
          rois: [
            { id: 'ROI001', roi: [10, 50, 10, 50, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
          ],
          next_roi_number: 2,
        }),
        makeField('f2', { preview_ready: false }),
      ],
    })

    const merged = mergeServerMetadataIntoDraft(localDraft, serverState)
    assert.equal(merged.revision, 6)
    assert.equal(merged.project_name, 'EditedLocally')
    assert.equal(merged.fields[0].rois.length, 2)
    assert.equal(merged.fields[0].preview_ready, true)
    assert.equal(merged.fields[0].source_sha256, 'abc123')
    assert.equal(merged.fields.length, 2)
    assert.equal(merged.fields[1].id, 'f2')
  })

  it('3-way merges concurrent server ROI/project edits without clobbering unsaved local edits and blocks revision downgrade', () => {
    const base = makeProject({
      revision: 5,
      project_name: 'BaseName',
      fields: [
        makeField('f1', {
          rois: [
            { id: 'ROI001', roi: [10, 50, 10, 50, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
            { id: 'ROI002', roi: [60, 80, 60, 80, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
          ],
          next_roi_number: 3,
        }),
      ],
    })

    // Local session deleted ROI002 and added ROI003 on f1
    const local = makeProject({
      revision: 5,
      project_name: 'BaseName',
      fields: [
        makeField('f1', {
          rois: [
            { id: 'ROI001', roi: [10, 50, 10, 50, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
            { id: 'ROI003', roi: [100, 140, 100, 140, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
          ],
          next_roi_number: 4,
        }),
      ],
    })

    // Remote session concurrently renamed project_name, edited ROI001, and added f2 + ROI004 on f1
    const serverNewer = makeProject({
      revision: 7,
      project_name: 'ConcurrentServerName',
      fields: [
        makeField('f1', {
          preview_ready: true,
          rois: [
            { id: 'ROI001', roi: [12, 52, 12, 52, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: 'remote' },
            { id: 'ROI002', roi: [60, 80, 60, 80, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
            { id: 'ROI004', roi: [150, 180, 150, 180, 1, 9], z_confirmed: true, z_source: 'global', decision: 'keep', note: '' },
          ],
          next_roi_number: 5,
        }),
        makeField('f2'),
      ],
    })

    const res = reconcileServerState({
      base,
      local,
      server: serverNewer,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 2,
      force: false,
    })

    assert.equal(res.ignored, false)
    assert.equal(res.replaced, false)
    assert.equal(res.next.revision, 7)
    // project_name was untouched locally so server's concurrent change wins
    assert.equal(res.next.project_name, 'ConcurrentServerName')
    // f1 gets remote ROI001 edit, remote ROI004 addition, keeps local ROI003, and respects local deletion of ROI002
    assert.deepEqual(
      res.next.fields[0].rois.map((r) => r.id),
      ['ROI001', 'ROI003', 'ROI004']
    )
    assert.deepEqual(res.next.fields[0].rois[0].roi, [12, 52, 12, 52, 1, 9])
    assert.equal(res.next.fields[0].next_roi_number, 5)
    assert.equal(res.next.fields.length, 2)

    // Anti-downgrade guard: stale GET response with revision < local.revision is ignored
    const stale = makeProject({ revision: 4, project_name: 'OldRevision' })
    const blocked = reconcileServerState({
      base: res.nextBase,
      local: res.next,
      server: stale,
      dirty: false,
      saveInFlight: false,
      startVersion: 2,
      currentVersion: 2,
      force: false,
    })
    assert.equal(blocked.ignored, true)
    assert.equal(blocked.next.revision, 7)
    assert.equal(blocked.next.project_name, 'ConcurrentServerName')
  })

  it('auto-renumbers simultaneous new ROI001 boxes on the same field so both persist', () => {
    const base = makeProject({
      revision: 18,
      fields: [makeField('f1', { rois: [], next_roi_number: 1 })],
    })
    const tabBLocal = makeProject({
      revision: 18,
      fields: [
        makeField('f1', {
          rois: [
            {
              id: 'ROI001',
              roi: [102, 143, 108, 145, 1, 9],
              z_confirmed: true,
              z_source: 'global',
              decision: 'keep',
              note: '',
            },
          ],
          next_roi_number: 2,
        }),
      ],
    })
    const tabAServer = makeProject({
      revision: 19,
      fields: [
        makeField('f1', {
          rois: [
            {
              id: 'ROI001',
              roi: [140, 179, 109, 144, 1, 9],
              z_confirmed: true,
              z_source: 'global',
              decision: 'keep',
              note: '',
            },
          ],
          next_roi_number: 2,
        }),
      ],
    })

    const res = reconcileServerState({
      base,
      local: tabBLocal,
      server: tabAServer,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 2,
      force: false,
    })

    assert.equal(res.conflicts.length, 0)
    assert.equal(res.next.revision, 19)
    assert.equal(res.next.fields[0].rois.length, 2)
    assert.deepEqual(res.next.fields[0].rois[0].roi, [140, 179, 109, 144, 1, 9])
    assert.equal(res.next.fields[0].rois[0].id, 'ROI001')
    assert.deepEqual(res.next.fields[0].rois[1].roi, [102, 143, 108, 145, 1, 9])
    assert.equal(res.next.fields[0].rois[1].id, 'ROI002')
    assert.equal(res.next.fields[0].next_roi_number, 3)
    assert.deepEqual(res.remappedRoiIds, { f1: { ROI001: 'ROI002' } })
  })

  it('merges distinct properties on same ROI & same method, flags true same-leaf conflicts, and prevents save downgrade', () => {
    const base = makeProject({ revision: 10 })
    const local = makeProject({
      revision: 10,
      method: {
        ...base.method,
        selection_rule: 'local rule edit',
      },
      fields: [
        makeField('f1', {
          rois: [
            {
              ...base.fields[0].rois[0],
              note: 'local note',
              updated_at: '2026-11-22T14:00:01.000Z',
            },
          ],
        }),
      ],
    })
    const server = makeProject({
      revision: 11,
      method: {
        ...base.method,
        roles: {
          ...base.method.roles,
          target: { ...base.method.roles.target, threshold: 2222 },
        },
      },
      fields: [
        makeField('f1', {
          rois: [
            {
              ...base.fields[0].rois[0],
              roi: [15, 55, 15, 55, 1, 9],
              updated_at: '2026-11-22T14:00:02.000Z',
            },
          ],
        }),
      ],
    })

    const merged = reconcileServerState({
      base,
      local,
      server,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 2,
      force: false,
    })
    assert.equal(merged.conflicts.length, 0)
    assert.equal(merged.next.revision, 11)
    assert.equal(merged.next.fields[0].rois[0].note, 'local note')
    assert.deepEqual(merged.next.fields[0].rois[0].roi, [15, 55, 15, 55, 1, 9])
    assert.equal(merged.next.method.selection_rule, 'local rule edit')
    assert.equal(merged.next.method.roles.target.threshold, 2222)

    // True same-leaf conflict (both edit ROI001 coords differently) must NOT advance revision silently
    const conflictServer = makeProject({
      revision: 12,
      fields: [
        makeField('f1', {
          rois: [{ ...base.fields[0].rois[0], roi: [20, 60, 20, 60, 1, 9] }],
        }),
      ],
    })
    const conflictLocal = makeProject({
      revision: 10,
      fields: [
        makeField('f1', {
          rois: [{ ...base.fields[0].rois[0], roi: [30, 70, 30, 70, 1, 9] }],
        }),
      ],
    })
    const conflicted = reconcileServerState({
      base,
      local: conflictLocal,
      server: conflictServer,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 2,
      force: false,
    })
    assert.equal(conflicted.conflicts.length, 1)
    assert.equal(conflicted.next.revision, 10)

    // Delayed POST /api/save returning rev 17 after GET already accepted rev 18 must NOT downgrade
    const cur18 = makeProject({ revision: 18, project_name: 'Committed18' })
    const saved17 = makeProject({ revision: 17, project_name: 'DelayedSave17' })
    const saveRes = applySaveResponse({
      current: cur18,
      base: cur18,
      saved: saved17,
      versionMatches: true,
    })
    assert.equal(saveRes.downgradedIgnored, true)
    assert.equal(saveRes.next.revision, 18)
    assert.equal(saveRes.next.project_name, 'Committed18')
    assert.equal(saveRes.nextBase.revision, 18)
  })

  it('undoes merged local create/modify/delete without removing remote ROIs and preserves both drafts on ambiguity', () => {
    const remoteRoi = {
      id: 'ROI001',
      roi: [138, 177, 109, 144, 1, 9] as [number, number, number, number, number, number],
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: '2026-11-23T05:30:08.355Z',
    }
    const localInitialRoi = {
      id: 'ROI001',
      roi: [102, 143, 108, 145, 1, 9] as [number, number, number, number, number, number],
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: '2026-11-23T05:30:09.100Z',
    }
    const stack: RoiUndoEntry[] = [
      {
        kind: 'create',
        fieldId: 'A',
        roiId: 'ROI001',
        createdRoi: localInitialRoi,
        prevStatus: 'unreviewed',
      },
    ]

    // After 3-way merge remaps local ROI001 -> ROI002
    const remappedStack = remapUndoStack(stack, { A: { ROI001: 'ROI002' } })
    assert.equal(remappedStack[0].roiId, 'ROI002')

    const mergedField = makeField('A', {
      status: 'selected',
      next_roi_number: 3,
      rois: [remoteRoi, { ...localInitialRoi, id: 'ROI002' }],
    })

    const undoCreate = applyFieldUndo(mergedField, remappedStack[0])
    assert.equal(undoCreate.applied, true)
    assert.equal(undoCreate.ambiguous, false)
    assert.deepEqual(undoCreate.nextField.rois, [remoteRoi])
    assert.equal(undoCreate.nextField.status, 'selected')

    // Modify undo reverts only modified coordinates while keeping remote ROI and concurrent note
    const modEntry: RoiUndoEntry = {
      kind: 'modify',
      fieldId: 'A',
      roiId: 'ROI001',
      beforeRoi: remoteRoi,
      afterRoi: { ...remoteRoi, roi: [130, 177, 109, 144, 1, 9] },
      prevStatus: 'selected',
    }
    const fieldWithRemoteNote = makeField('A', {
      rois: [{ ...remoteRoi, roi: [130, 177, 109, 144, 1, 9], note: 'remote note kept' }],
    })
    const undoMod = applyFieldUndo(fieldWithRemoteNote, modEntry)
    assert.equal(undoMod.applied, true)
    assert.equal(undoMod.ambiguous, false)
    assert.deepEqual(undoMod.nextField.rois[0].roi, [138, 177, 109, 144, 1, 9])
    assert.equal(undoMod.nextField.rois[0].note, 'remote note kept')

    // Ambiguous concurrent coordinate edit preserves both remote ROI and local draft
    const fieldWithDivergentCoords = makeField('A', {
      next_roi_number: 2,
      rois: [{ ...remoteRoi, roi: [110, 150, 109, 144, 1, 9] }],
    })
    const undoAmbiguousMod = applyFieldUndo(fieldWithDivergentCoords, modEntry)
    assert.equal(undoAmbiguousMod.ambiguous, true)
    assert.equal(undoAmbiguousMod.nextField.rois.length, 2)
    assert.deepEqual(undoAmbiguousMod.nextField.rois[0].roi, [110, 150, 109, 144, 1, 9])
    assert.deepEqual(undoAmbiguousMod.nextField.rois[1].roi, [138, 177, 109, 144, 1, 9])

    // Delete undo when deleted ID is occupied by a different remote ROI renumbers and keeps both
    const delEntry: RoiUndoEntry = {
      kind: 'delete',
      fieldId: 'A',
      roiId: 'ROI001',
      deletedRoi: localInitialRoi,
      prevIndex: 0,
      prevStatus: 'selected',
    }
    const fieldOccupied = makeField('A', {
      next_roi_number: 2,
      rois: [remoteRoi],
    })
    const undoDel = applyFieldUndo(fieldOccupied, delEntry)
    assert.equal(undoDel.applied, true)
    assert.equal(undoDel.ambiguous, true)
    assert.equal(undoDel.nextField.rois.length, 2)
    assert.equal(undoDel.nextField.rois[0].id, 'ROI001')
    assert.equal(undoDel.nextField.rois[1].id, 'ROI002')
  })

  it('resolves same-leaf conflicts by choosing local or server values while preserving non-conflicting edits', () => {
    const base = makeProject({ revision: 22 })
    const local = makeProject({
      revision: 22,
      project_name: 'LocalProjectRename',
      fields: [
        makeField('f1', {
          rois: [{ ...base.fields[0].rois[0], note: 'Local competing note' }],
        }),
      ],
    })
    const server = makeProject({
      revision: 23,
      fields: [
        makeField('f1', {
          rois: [{ ...base.fields[0].rois[0], note: 'Remote competing note' }],
        }),
      ],
    })
    const rec = reconcileServerState({
      base,
      local,
      server,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 2,
      force: false,
    })
    assert.equal(rec.conflicts.length, 1)

    const resolvedKeepServer = resolveMergedProjectConflicts(
      rec.next,
      server,
      'keep_server',
      rec.conflicts
    )
    assert.equal(resolvedKeepServer.revision, 23)
    assert.equal(resolvedKeepServer.project_name, 'LocalProjectRename')
    assert.equal(resolvedKeepServer.fields[0].rois[0].note, 'Remote competing note')

    const resolvedKeepLocal = resolveMergedProjectConflicts(
      rec.next,
      server,
      'keep_local',
      rec.conflicts
    )
    assert.equal(resolvedKeepLocal.revision, 23)
    assert.equal(resolvedKeepLocal.project_name, 'LocalProjectRename')
    assert.equal(resolvedKeepLocal.fields[0].rois[0].note, 'Local competing note')
  })

  it('blocks local undo from deleting a same-coord ROI shared/folded with a remote session (P1-2A)', () => {
    const base = makeProject({
      revision: 10,
      fields: [makeField('f1', { next_roi_number: 1, rois: [] })],
    })
    const sameCoords = [103, 142, 109, 144, 1, 9] as [number, number, number, number, number, number]
    const localRoi = {
      id: 'ROI001',
      roi: sameCoords,
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: '2026-11-24T01:00:00.000Z',
    }
    const remoteRoi = {
      id: 'ROI001',
      roi: sameCoords,
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: '2026-11-24T01:00:02.000Z',
    }
    const local = makeProject({
      revision: 10,
      fields: [makeField('f1', { status: 'selected', next_roi_number: 2, rois: [localRoi] })],
    })
    const server = makeProject({
      revision: 11,
      fields: [makeField('f1', { status: 'selected', next_roi_number: 2, rois: [remoteRoi] })],
    })

    const rec = reconcileServerState({
      base,
      local,
      server,
      dirty: true,
      saveInFlight: false,
      startVersion: 1,
      currentVersion: 1,
      force: false,
    })
    assert.deepEqual(rec.foldedRemoteRoiIds, { f1: ['ROI001'] })

    const stack: RoiUndoEntry[] = [
      {
        kind: 'create',
        fieldId: 'f1',
        roiId: 'ROI001',
        createdRoi: localRoi,
        prevStatus: 'unreviewed',
      },
    ]
    const updatedStack = remapUndoStack(stack, rec.remappedRoiIds, rec.foldedRemoteRoiIds)
    assert.equal((updatedStack[0] as Extract<RoiUndoEntry, { kind: 'create' }>).remoteShared, true)

    const undoBlocked = applyFieldUndo(rec.next.fields[0], updatedStack[0])
    assert.equal(undoBlocked.applied, false)
    assert.equal(undoBlocked.ambiguous, true)
    assert.equal(undoBlocked.nextField.rois.length, 1)
    assert.equal(undoBlocked.nextField.rois[0].created_at, '2026-11-24T01:00:02.000Z')

    // Even without remoteShared flag, created_at mismatch prevents deleting a remote ROI
    const undoCreatedAtBlocked = applyFieldUndo(server.fields[0], stack[0])
    assert.equal(undoCreatedAtBlocked.applied, false)
    assert.equal(undoCreatedAtBlocked.ambiguous, true)
    assert.equal(undoCreatedAtBlocked.nextField.rois.length, 1)
  })

  it('supports clean single-user create -> note edit -> undo note -> undo create and preserves post-conflict unrelated edits (P1-1 & Carbon)', () => {
    const createdAt = '2026-11-24T02:00:00.000Z'
    const baseRoi = {
      id: 'ROI001',
      roi: [10, 20, 30, 40, 1, 9] as [number, number, number, number, number, number],
      z_confirmed: true,
      z_source: 'global' as const,
      decision: 'keep' as const,
      note: '',
      created_at: createdAt,
    }
    const afterNoteRoi = { ...baseRoi, note: 'single-user note' }
    const fieldWithNote = makeField('f1', { status: 'selected', next_roi_number: 2, rois: [afterNoteRoi] })

    const noteModEntry: RoiUndoEntry = {
      kind: 'modify',
      fieldId: 'f1',
      roiId: 'ROI001',
      beforeRoi: baseRoi,
      afterRoi: afterNoteRoi,
      prevStatus: 'selected',
    }
    const createEntry: RoiUndoEntry = {
      kind: 'create',
      fieldId: 'f1',
      roiId: 'ROI001',
      createdRoi: baseRoi,
      prevStatus: 'unreviewed',
    }

    const step1 = applyFieldUndo(fieldWithNote, noteModEntry)
    assert.equal(step1.applied, true)
    assert.equal(step1.ambiguous, false)
    assert.equal(step1.nextField.rois[0].note, '')

    const step2 = applyFieldUndo(step1.nextField, createEntry)
    assert.equal(step2.applied, true)
    assert.equal(step2.ambiguous, false)
    assert.equal(step2.nextField.rois.length, 0)
    assert.equal(step2.nextField.status, 'unreviewed')

    // Post-conflict unrelated edit (e.g. review_note after dismissing modal) re-reconciles cleanly with remote ROI004
    const anc = makeProject({ revision: 20 })
    const serverAfterB = makeProject({
      revision: 21,
      fields: [
        makeField('f1', {
          next_roi_number: 5,
          rois: [
            { ...anc.fields[0].rois[0], note: 'tabB note' },
            {
              id: 'ROI004',
              roi: [50, 60, 70, 80, 1, 9],
              z_confirmed: true,
              z_source: 'global',
              decision: 'keep',
              note: '',
            },
          ],
        }),
      ],
    })
    const localAfterDismissAndEdit = makeProject({
      revision: 20,
      fields: [
        makeField('f1', {
          review_note: 'unrelated local review note after Esc',
          rois: [{ ...anc.fields[0].rois[0], note: 'tabA note' }],
        }),
      ],
    })
    const reRec = reconcileServerState({
      base: anc,
      local: localAfterDismissAndEdit,
      server: serverAfterB,
      dirty: true,
      saveInFlight: false,
      startVersion: 3,
      currentVersion: 3,
      force: false,
    })
    assert.equal(reRec.conflicts.length, 1)
    assert.equal(reRec.conflicts[0].path, 'fields.f1.rois.ROI001.note')
    const keepSrv = resolveMergedProjectConflicts(reRec.next, serverAfterB, 'keep_server', reRec.conflicts)
    assert.equal(keepSrv.revision, 21)
    assert.equal(keepSrv.fields[0].review_note, 'unrelated local review note after Esc')
    assert.equal(keepSrv.fields[0].rois.find((r) => r.id === 'ROI004')?.id, 'ROI004')
    assert.equal(keepSrv.fields[0].rois.find((r) => r.id === 'ROI001')?.note, 'tabB note')
  })
})

describe('concurrent field edits', () => {
  const merge = (base: BackendProject, local: BackendProject, server: BackendProject) =>
    reconcileServerState({ base, local, server, dirty: true, saveInFlight: false, startVersion: 1, currentVersion: 1, force: false })

  it('treats an empty field and a concurrent ROI addition as one conflict', () => {
    const base = makeProject({ fields: [makeField('f1', { status: 'unreviewed', rois: [] })] })
    const local = makeProject({ fields: [makeField('f1', { status: 'empty', rois: [], review_note: 'local note' })] })
    const pending = { ...makeField('f1').rois[0], decision: 'pending' as const }
    const server = makeProject({ revision: 6, fields: [makeField('f1', { status: 'unreviewed', rois: [pending] })] })
    const result = merge(base, local, server)
    assert.deepEqual(result.conflicts.map((conflict) => conflict.path), ['fields.f1.__status_rois__'])
    assert.equal(result.next.revision, local.revision)
    const keepLocal = resolveMergedProjectConflicts(result.next, server, 'keep_local', result.conflicts)
    assert.equal(keepLocal.fields[0].status, 'empty')
    assert.deepEqual(keepLocal.fields[0].rois, [])
    const keepServer = resolveMergedProjectConflicts(result.next, server, 'keep_server', result.conflicts)
    assert.equal(keepServer.fields[0].status, 'unreviewed')
    assert.deepEqual(keepServer.fields[0].rois, [pending])
    assert.equal(keepServer.fields[0].review_note, 'local note')
  })

  it('refuses to report keep-local success after a field was deleted on the server', () => {
    const base = makeProject()
    const local = makeProject({ fields: [makeField('f1', { review_note: 'unsaved local draft' })] })
    const server = makeProject({ revision: 6, fields: [] })
    const result = merge(base, local, server)
    assert.deepEqual(result.conflicts.map((conflict) => conflict.path), ['fields.f1.__deleted__'])
    assert.deepEqual(result.conflicts[0].localValue, local.fields[0])
    assert.throws(() => resolveMergedProjectConflicts(result.next, server, 'keep_local', result.conflicts), /导出本地草稿/)
    assert.deepEqual(resolveMergedProjectConflicts(result.next, server, 'keep_server', result.conflicts).fields, [])
  })
})
