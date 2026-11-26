export interface CanvasViewKeyParams {
  fieldId: string
  displayMode: string
  isMip: boolean
  zSlice: number
  targetChannel: number
  cellChannel: number
  previewVersion?: number
}

export function buildCanvasViewKey(params: CanvasViewKeyParams): string {
  const layer = params.isMip ? 'mip' : `z${params.zSlice}`
  const ver = params.previewVersion ?? 0
  return `${params.fieldId}::${params.displayMode}::${layer}::${params.targetChannel}-${params.cellChannel}::${ver}`
}

export interface CanvasInteractionState {
  previewReady: boolean
  loadingComposite: boolean
  hasComposite: boolean
  loadedFieldId: string | null
  activeFieldId: string
  loadedViewKey?: string | null
  activeViewKey?: string
}

export interface CanvasCommitState {
  dragFieldId: string | null | undefined
  activeFieldId: string
  loadedFieldId: string | null
  loadingComposite: boolean
  dragViewKey?: string | null
  activeViewKey?: string
  loadedViewKey?: string | null
}

/**
 * Only allow pointer interaction (draw / select / move / resize / pan)
 * once the active field and view layer's preview image is decoded and composited.
 */
export function canInteractWithCanvas(state: CanvasInteractionState): boolean {
  if (!state.previewReady || state.loadingComposite || !state.hasComposite) {
    return false
  }
  if (state.loadedFieldId !== state.activeFieldId) {
    return false
  }
  if (state.activeViewKey !== undefined && state.loadedViewKey !== state.activeViewKey) {
    return false
  }
  return true
}

/**
 * Only commit an interactive ROI draw or edit if the drag started on the same
 * field and view layer (MIP / Z / display mode) that is currently active and composited.
 */
export function canCommitCanvasDrag(state: CanvasCommitState): boolean {
  if (state.loadingComposite || !state.dragFieldId) {
    return false
  }
  if (state.dragFieldId !== state.activeFieldId || state.loadedFieldId !== state.activeFieldId) {
    return false
  }
  if (state.activeViewKey !== undefined || state.dragViewKey !== undefined) {
    if (!state.dragViewKey || !state.activeViewKey) {
      return false
    }
    return (
      state.dragViewKey === state.activeViewKey &&
      state.loadedViewKey === state.activeViewKey
    )
  }
  return true
}
