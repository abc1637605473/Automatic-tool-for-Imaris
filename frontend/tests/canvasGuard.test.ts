import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  buildCanvasViewKey,
  canCommitCanvasDrag,
  canInteractWithCanvas,
} from '../src/utils/canvasGuard.ts'

describe('canvasGuard (P1-3 stale preview protection)', () => {
  it('blocks pointer interaction while preview is missing, loading, or belongs to a previous field', () => {
    assert.equal(
      canInteractWithCanvas({
        previewReady: false,
        loadingComposite: false,
        hasComposite: true,
        loadedFieldId: 'f2',
        activeFieldId: 'f2',
      }),
      false
    )
    assert.equal(
      canInteractWithCanvas({
        previewReady: true,
        loadingComposite: true,
        hasComposite: true,
        loadedFieldId: 'f1',
        activeFieldId: 'f2',
      }),
      false
    )
    assert.equal(
      canInteractWithCanvas({
        previewReady: true,
        loadingComposite: false,
        hasComposite: true,
        loadedFieldId: 'f1',
        activeFieldId: 'f2',
      }),
      false
    )
  })

  it('allows pointer interaction only when active field matches composited buffer', () => {
    assert.equal(
      canInteractWithCanvas({
        previewReady: true,
        loadingComposite: false,
        hasComposite: true,
        loadedFieldId: 'f2',
        activeFieldId: 'f2',
      }),
      true
    )
  })

  it('prevents committing a drag started on field A after switching to field B', () => {
    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f1',
        activeFieldId: 'f2',
        loadedFieldId: 'f2',
        loadingComposite: false,
      }),
      false
    )
    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f1',
        activeFieldId: 'f1',
        loadedFieldId: 'f1',
        loadingComposite: true,
      }),
      false
    )
    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f2',
        activeFieldId: 'f2',
        loadedFieldId: 'f2',
        loadingComposite: false,
      }),
      true
    )
  })

  it('invalidates active drag and blocks interaction/commit on MIP<->Z, Z<->Z, displayMode, or channel change', () => {
    const kMip = buildCanvasViewKey({
      fieldId: 'f1',
      displayMode: 'both',
      isMip: true,
      zSlice: 3,
      targetChannel: 2,
      cellChannel: 3,
      previewVersion: 0,
    })
    const kZ3 = buildCanvasViewKey({
      fieldId: 'f1',
      displayMode: 'both',
      isMip: false,
      zSlice: 3,
      targetChannel: 2,
      cellChannel: 3,
      previewVersion: 0,
    })
    const kZ5 = buildCanvasViewKey({
      fieldId: 'f1',
      displayMode: 'both',
      isMip: false,
      zSlice: 5,
      targetChannel: 2,
      cellChannel: 3,
      previewVersion: 0,
    })
    const kTargetOnly = buildCanvasViewKey({
      fieldId: 'f1',
      displayMode: 'target',
      isMip: false,
      zSlice: 5,
      targetChannel: 2,
      cellChannel: 3,
      previewVersion: 0,
    })

    assert.notEqual(kMip, kZ3)
    assert.notEqual(kZ3, kZ5)
    assert.notEqual(kZ5, kTargetOnly)

    assert.equal(
      canInteractWithCanvas({
        previewReady: true,
        loadingComposite: false,
        hasComposite: true,
        loadedFieldId: 'f1',
        activeFieldId: 'f1',
        loadedViewKey: kMip,
        activeViewKey: kZ3,
      }),
      false
    )

    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f1',
        activeFieldId: 'f1',
        loadedFieldId: 'f1',
        loadingComposite: false,
        dragViewKey: kMip,
        activeViewKey: kZ3,
        loadedViewKey: kZ3,
      }),
      false
    )

    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f1',
        activeFieldId: 'f1',
        loadedFieldId: 'f1',
        loadingComposite: false,
        dragViewKey: kZ3,
        activeViewKey: kZ5,
        loadedViewKey: kZ5,
      }),
      false
    )

    assert.equal(
      canCommitCanvasDrag({
        dragFieldId: 'f1',
        activeFieldId: 'f1',
        loadedFieldId: 'f1',
        loadingComposite: false,
        dragViewKey: kTargetOnly,
        activeViewKey: kTargetOnly,
        loadedViewKey: kTargetOnly,
      }),
      true
    )
  })
})
