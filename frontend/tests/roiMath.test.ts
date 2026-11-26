import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import type { BackendField, BackendRoi, EffectiveFieldStatus } from '../src/types.ts'
import {
  clamp,
  fieldEffectiveStatus,
  fromPoints,
  groupsOf,
  keptCount,
  moveRoi,
  resizeRoi,
  roiHandles,
  roiRect,
  roiWarnings,
  STATUS_META,
  toScreen,
  toWorld,
  validRoi,
  type ResizeHandle,
} from '../src/utils/roiMath.ts'

function makeField(overrides: Partial<BackendField> = {}): BackendField {
  return {
    id: 'f1',
    name: 'WT_M1_S1_F1.oib',
    path: 'C:/data/WT_M1_S1_F1.oib',
    format: 'OIB',
    size_xyz: [512, 512, 20],
    spacing_xyz_um: [0.2, 0.2, 1.0],
    channels: ['DAPI', 'MOAB2', 'IBA1', 'CD68'],
    preview_ready: true,
    status: 'unreviewed',
    review_note: '',
    next_roi_number: 1,
    sample: { group: 'WT', mouse_id: 'M1', section_id: 'S1', field_id: 'F1' },
    rois: [],
    ...overrides,
  }
}

describe('clamp', () => {
  it('clamps below, inside, and above range', () => {
    assert.equal(clamp(-5, 1, 10), 1)
    assert.equal(clamp(4, 1, 10), 4)
    assert.equal(clamp(99, 1, 10), 10)
    assert.equal(clamp(5, 5, 5), 5)
  })
})

describe('fromPoints (1-based inclusive pixel coordinates)', () => {
  const sizes: [number, number, number] = [512, 512, 20]

  it('converts standard drag to exact 1-based inclusive bounds', () => {
    assert.deepEqual(fromPoints({ x: 10, y: 20 }, { x: 50, y: 60 }, sizes), [11, 50, 21, 60, 1, 20])
  })

  it('handles reverse drag identically to forward drag', () => {
    assert.deepEqual(
      fromPoints({ x: 50, y: 60 }, { x: 10, y: 20 }, sizes),
      fromPoints({ x: 10, y: 20 }, { x: 50, y: 60 }, sizes)
    )
  })

  it('maps full world extent [0, nx] x [0, ny] to [1, nx, 1, ny, 1, nz]', () => {
    assert.deepEqual(fromPoints({ x: 0, y: 0 }, { x: 512, y: 512 }, sizes), [1, 512, 1, 512, 1, 20])
  })

  it('collapses zero-area click to a valid 1x1 pixel ROI', () => {
    assert.deepEqual(fromPoints({ x: 10.3, y: 20.7 }, { x: 10.3, y: 20.7 }, sizes), [11, 11, 21, 21, 1, 20])
  })

  it('remains stable under sub-epsilon floating-point jitter on pixel boundaries', () => {
    assert.deepEqual(
      fromPoints({ x: 10 - 1e-9, y: 20 - 1e-9 }, { x: 50 + 1e-9, y: 60 + 1e-9 }, sizes),
      [11, 50, 21, 60, 1, 20]
    )
  })

  it('clamps out-of-bounds drag coordinates into image extent', () => {
    assert.deepEqual(fromPoints({ x: -100, y: -50 }, { x: 999, y: 800 }, sizes), [1, 512, 1, 512, 1, 20])
    assert.deepEqual(fromPoints({ x: -20, y: -10 }, { x: -5, y: -2 }, sizes), [1, 1, 1, 1, 1, 20])
    assert.deepEqual(fromPoints({ x: 600, y: 600 }, { x: 700, y: 700 }, sizes), [512, 512, 512, 512, 1, 20])
  })
})

describe('toWorld / toScreen coordinate transforms', () => {
  it('round-trips accurately under pan and zoom', () => {
    const vp = { scale: 2.5, ox: -120, oy: 45 }
    const s = toScreen(128.4, 256.8, vp)
    const w = toWorld(s.x, s.y, vp)
    assert.ok(Math.abs(w.x - 128.4) < 1e-12)
    assert.ok(Math.abs(w.y - 256.8) < 1e-12)
  })
})

describe('roiRect & roiHandles', () => {
  it('computes 0-based pixel-edge rect and 8 handle positions', () => {
    const r: [number, number, number, number, number, number] = [11, 50, 21, 60, 3, 15]
    assert.deepEqual(roiRect(r), { x: 10, y: 20, w: 40, h: 40 })
    assert.deepEqual(roiHandles(r), {
      nw: [10, 20],
      n: [30, 20],
      ne: [50, 20],
      e: [50, 40],
      se: [50, 60],
      s: [30, 60],
      sw: [10, 60],
      w: [10, 40],
    })
  })

  it('represents a 1x1 pixel ROI with unit width and height', () => {
    assert.deepEqual(roiRect([5, 5, 8, 8, 1, 1]), { x: 4, y: 7, w: 1, h: 1 })
  })
})

describe('moveRoi', () => {
  const sizes: [number, number, number] = [100, 80, 12]
  const base: [number, number, number, number, number, number] = [21, 40, 11, 30, 4, 9]

  it('shifts ROI and preserves dimensions and Z bounds', () => {
    assert.deepEqual(moveRoi(base, 5.4, -3.6, sizes), [26, 45, 7, 26, 4, 9])
  })

  it('clamps at min and max image boundaries without shrinking ROI', () => {
    assert.deepEqual(moveRoi(base, -50, -50, sizes), [1, 20, 1, 20, 4, 9])
    assert.deepEqual(moveRoi(base, 200, 200, sizes), [81, 100, 61, 80, 4, 9])
  })
})

describe('resizeRoi', () => {
  const sizes: [number, number, number] = [100, 80, 12]
  const base: [number, number, number, number, number, number] = [21, 40, 11, 30, 4, 9]

  it('resizes each of the 8 handles while preserving Z range', () => {
    const cases: [ResizeHandle, { x: number; y: number }, [number, number, number, number, number, number]][] = [
      ['nw', { x: 10, y: 5 }, [11, 40, 6, 30, 4, 9]],
      ['n', { x: 99, y: 5 }, [21, 40, 6, 30, 4, 9]],
      ['ne', { x: 55, y: 5 }, [21, 55, 6, 30, 4, 9]],
      ['e', { x: 55, y: 99 }, [21, 55, 11, 30, 4, 9]],
      ['se', { x: 55, y: 45 }, [21, 55, 11, 45, 4, 9]],
      ['s', { x: 0, y: 45 }, [21, 40, 11, 45, 4, 9]],
      ['sw', { x: 10, y: 45 }, [11, 40, 11, 45, 4, 9]],
      ['w', { x: 10, y: 0 }, [11, 40, 11, 30, 4, 9]],
    ]
    for (const [handle, pt, expected] of cases) {
      assert.deepEqual(resizeRoi(base, handle, pt, sizes), expected, `handle ${handle}`)
    }
  })

  it('prevents inversion and clamps to image bounds', () => {
    // Dragging west edge past east edge collapses to minimum 1px at east edge (x=40)
    assert.deepEqual(resizeRoi(base, 'w', { x: 90, y: 20 }, sizes), [40, 40, 11, 30, 4, 9])
    // Dragging south-east beyond image extent clamps to (100, 80)
    assert.deepEqual(resizeRoi(base, 'se', { x: 999, y: 999 }, sizes), [21, 100, 11, 80, 4, 9])
  })
})

describe('validRoi', () => {
  const sizes: [number, number, number] = [512, 512, 20]

  it('accepts valid 1-based inclusive integer 6-tuples', () => {
    assert.equal(validRoi([1, 512, 1, 512, 1, 20], sizes), true)
    assert.equal(validRoi([10, 10, 20, 20, 5, 5], sizes), true)
  })

  it('rejects malformed, non-integer, inverted, or out-of-bounds ROIs', () => {
    assert.equal(validRoi([1, 10, 1, 10], sizes), false)
    assert.equal(validRoi([1.5, 10, 1, 10, 1, 5], sizes), false)
    assert.equal(validRoi([Number.NaN, 10, 1, 10, 1, 5], sizes), false)
    assert.equal(validRoi([20, 10, 1, 10, 1, 5], sizes), false)
    assert.equal(validRoi([0, 10, 1, 10, 1, 5], sizes), false)
    assert.equal(validRoi([1, 513, 1, 10, 1, 5], sizes), false)
    assert.equal(validRoi([1, 10, 1, 10, 1, 21], sizes), false)
  })
})

describe('roiWarnings', () => {
  it('returns no warnings for interior non-overlapping ROI', () => {
    const r1: BackendRoi = { id: 'R1', roi: [20, 60, 20, 60, 3, 10], decision: 'keep', note: '' }
    const r2: BackendRoi = { id: 'R2', roi: [20, 60, 20, 60, 11, 18], decision: 'keep', note: '' }
    const f = makeField({ rois: [r1, r2] })
    // XY overlaps, Z is disjoint -> no 3D overlap warning
    assert.deepEqual(roiWarnings(r1, f), [])
  })

  it('flags XY edge, Z boundary, and 3D overlap warnings', () => {
    const r1: BackendRoi = { id: 'R1', roi: [1, 50, 20, 60, 1, 10], decision: 'keep', note: '' }
    const r2: BackendRoi = { id: 'R2', roi: [40, 80, 50, 90, 8, 15], decision: 'keep', note: '' }
    const f = makeField({ rois: [r1, r2] })
    const w = roiWarnings(r1, f)
    assert.equal(w.length, 3)
    assert.match(w[0], /XY/)
    assert.match(w[1], /Z/)
    assert.match(w[2], /R2/)
  })
})

describe('keptCount & groupsOf', () => {
  it('counts only kept ROIs', () => {
    const f = makeField({
      rois: [
        { id: 'R1', roi: [1, 10, 1, 10, 1, 5], decision: 'keep', note: '' },
        { id: 'R2', roi: [20, 30, 1, 10, 1, 5], decision: 'pending', note: '' },
        { id: 'R3', roi: [40, 50, 1, 10, 1, 5], decision: 'keep', note: '' },
      ],
    })
    assert.equal(keptCount(f), 2)
  })

  it('groups items honoring custom order, numeric sorting, and fallback label', () => {
    const rows = [
      { g: 'M10' },
      { g: '' },
      { g: 'M2' },
      { g: 'WT' },
    ]
    const res = groupsOf(rows, (r) => r.g, ['WT'])
    const keys = res.map(([k]) => k)
    assert.equal(keys[0], 'WT')
    assert.ok(keys.includes('未填写'))
    assert.ok(keys.indexOf('M2') < keys.indexOf('M10'))
  })
})

describe('fieldEffectiveStatus & STATUS_META', () => {
  it('prioritizes valid batch status (including retrying) over sample/ROI/field status', () => {
    const f = makeField({
      status: 'selected',
      sample_review: {
        eligible: false,
        needs_review: true,
        source_alternative: false,
        reasons: ['缺少鼠号'],
        duplicate_ids: [],
      },
    })
    assert.equal(fieldEffectiveStatus(f, new Map([[f.path, 'retrying']])), 'retrying')
    assert.equal(fieldEffectiveStatus(f, new Map([[f.path, 'complete']])), 'complete')
    assert.equal(fieldEffectiveStatus(f, new Map([[f.path, 'needs_repair']])), 'needs_repair')
    // Unknown batch status falls back to needs_review
    assert.equal(fieldEffectiveStatus(f, new Map([[f.path, 'unknown_state']])), 'needs_review')
  })

  it('falls through needs_review -> source_alternative -> pending -> field.status', () => {
    const emptyBatch = new Map<string, string>()
    const altField = makeField({
      status: 'selected',
      sample_review: {
        eligible: false,
        needs_review: false,
        source_alternative: true,
        reasons: [],
        duplicate_ids: ['f1', 'f2'],
        primary_id: 'f2',
      },
    })
    assert.equal(fieldEffectiveStatus(altField, emptyBatch), 'source_alternative')

    const pendingField = makeField({
      status: 'selected',
      rois: [{ id: 'R1', roi: [1, 10, 1, 10, 1, 5], decision: 'pending', note: '' }],
    })
    assert.equal(fieldEffectiveStatus(pendingField, emptyBatch), 'pending')

    const cleanField = makeField({ status: 'empty' })
    assert.equal(fieldEffectiveStatus(cleanField, emptyBatch), 'empty')
  })

  it('defines complete color-blind-friendly metadata with distinct glyphs for semantic states', () => {
    const semanticStates: EffectiveFieldStatus[] = [
      'complete',
      'selected',
      'pending',
      'unreviewed',
      'needs_review',
      'source_alternative',
      'empty',
      'excluded',
      'running',
      'retrying',
      'queued',
      'stopped',
      'failed',
      'needs_repair',
    ]
    const glyphs = new Set<string>()
    for (const st of Object.keys(STATUS_META) as EffectiveFieldStatus[]) {
      const m = STATUS_META[st]
      assert.ok(m.label.length > 0, `missing label for ${st}`)
      assert.ok(m.glyph.length > 0, `missing glyph for ${st}`)
      assert.ok(m.dot.length > 0, `missing dot color for ${st}`)
    }
    for (const st of semanticStates) {
      assert.ok(!glyphs.has(STATUS_META[st].glyph), `duplicate glyph for semantic state ${st}: ${STATUS_META[st].glyph}`)
      glyphs.add(STATUS_META[st].glyph)
    }
  })
})
